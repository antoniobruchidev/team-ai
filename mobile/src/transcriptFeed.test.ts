import { AppState } from 'react-native';
import { reportFailure } from './authSignal';
import { noteAnswer, setUnreachable } from './reach';
import { connectTranscript } from './transcriptFeed';

const mockUrl = { signedOut: false };
jest.mock('./api', () => {
  const actual = jest.requireActual('./api');
  return {
    ApiError: actual.ApiError,
    socketUrl: (path: string, opts: { unlock?: boolean } = {}) => {
      if (mockUrl.signedOut) throw new actual.ApiError(401, null, 'Not signed in');
      return { url: `wss://100.64.0.1:7443${path}?token=tok${opts.unlock ? '&unlock=u' : ''}`, headers: { 'User-Agent': 'TeamAI-App/1.0' } };
    },
  };
});
jest.mock('./authSignal', () => ({ reportFailure: jest.fn() }));

class FakeSocket {
  static all: FakeSocket[] = [];
  readyState = 0;
  sent: unknown[] = [];
  closed = false;
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: unknown }) => void) | null = null;
  onclose: ((e: { code: number }) => void) | null = null;
  constructor(
    public url: string,
    public protocols: unknown,
    public options: { headers: Record<string, string> },
  ) {
    FakeSocket.all.push(this);
  }
  send(data: unknown) {
    this.sent.push(data);
  }
  close() {
    this.closed = true;
    this.readyState = 3;
  }
  // server side
  open() {
    this.readyState = 1;
    this.onopen?.();
  }
  frame(data: unknown) {
    this.onmessage?.({ data: typeof data === 'object' && !(data instanceof ArrayBuffer) ? JSON.stringify(data) : data });
  }
  drop(code = 1006) {
    this.readyState = 3;
    this.onclose?.({ code });
  }
}
const last = () => FakeSocket.all[FakeSocket.all.length - 1]!;

let toApp: (state: string) => void = () => {};
const removeApp = jest.fn();
const path = '/ws/operator/demo/transcript';

function begin(target: { path: string; unlock?: boolean } = { path }) {
  const log: unknown[] = [];
  const feed = connectTranscript(target, {
    onFrame: (frame) => log.push(frame),
    onClosed: (code) => log.push(`closed ${code}`),
  });
  return { log, feed };
}
/** The socket closes without having opened, and the wait for the next one passes. `answered`: TeamAI
 * answered an API call before each close. */
function refuse(times: number, answered: boolean) {
  for (let i = 0; i < times; i++) {
    if (answered) noteAnswer();
    last().drop();
    jest.advanceTimersByTime(10_000);
  }
}

beforeEach(() => {
  jest.useFakeTimers();
  mockUrl.signedOut = false;
  setUnreachable(false);
  (reportFailure as jest.Mock).mockClear();
  removeApp.mockClear();
  FakeSocket.all = [];
  (global as { WebSocket: unknown }).WebSocket = FakeSocket;
  (AppState as { currentState: string }).currentState = 'active';
  jest.spyOn(AppState, 'addEventListener').mockImplementation(((_: string, fn: (s: string) => void) => {
    toApp = fn;
    return { remove: removeApp };
  }) as never);
});
afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

it('opens the path with the session, and the unlock only when asked to', () => {
  begin();
  expect(last().url).toBe('wss://100.64.0.1:7443/ws/operator/demo/transcript?token=tok');
  expect(last().options.headers['User-Agent']).toBe('TeamAI-App/1.0');
  begin({ path: '/ws/super/transcript', unlock: true });
  expect(last().url).toBe('wss://100.64.0.1:7443/ws/super/transcript?token=tok&unlock=u');
});

it('hands over each frame parsed, and drops what is not JSON', () => {
  const { log } = begin();
  last().open();
  last().frame({ type: 'start', epoch: 1 });
  last().frame('{"half');
  last().frame(new ArrayBuffer(2));
  last().frame({ type: 'put', epoch: 1 });
  expect(log).toEqual([{ type: 'start', epoch: 1 }, { type: 'put', epoch: 1 }]);
});

it('sends JSON on an open socket and nothing otherwise', () => {
  const { feed } = begin();
  feed.send({ older: 'a', epoch: 1 }); // not open yet
  const first = last();
  first.open();
  feed.send({ older: 'b', epoch: 1 });
  first.drop();
  feed.send({ older: 'c', epoch: 1 }); // waiting for the next socket
  jest.advanceTimersByTime(1000);
  last().open();
  feed.close();
  feed.send({ older: 'd', epoch: 1 });
  expect(FakeSocket.all.map((s) => s.sent)).toEqual([['{"older":"b","epoch":1}'], []]);
});

it('reconnects after 1, 2, 5 and 10 s while TeamAI answers, and a frame starts the waits over', () => {
  begin();
  last().open();
  last().frame({ type: 'start' });
  for (const wait of [1000, 2000, 5000, 10_000]) {
    const before = FakeSocket.all.length;
    noteAnswer();
    last().drop();
    jest.advanceTimersByTime(wait - 1);
    expect(FakeSocket.all).toHaveLength(before);
    jest.advanceTimersByTime(1);
    expect(FakeSocket.all).toHaveLength(before + 1);
  }
  last().open();
  last().frame({ type: 'start' });
  last().drop();
  jest.advanceTimersByTime(1000);
  expect(FakeSocket.all).toHaveLength(6);
});

it.each([4401, 4403, 4404, 4409, 4423])('ends for good on %i', (code) => {
  const { log } = begin();
  last().open();
  last().drop(code);
  toApp('active');
  jest.advanceTimersByTime(60_000);
  expect(FakeSocket.all).toHaveLength(1);
  expect(log).toEqual([`closed ${code}`]);
  expect(reportFailure).toHaveBeenCalledTimes(code === 4401 || code === 4409 ? 1 : 0);
  expect(removeApp).toHaveBeenCalledTimes(1);
});

it('ends with 4401 and goes to the gate without a session', () => {
  mockUrl.signedOut = true;
  expect(begin().log).toEqual(['closed 4401']);
  expect(reportFailure).toHaveBeenCalledTimes(1);
});

it('closes in the background and opens again on return', () => {
  const { log } = begin();
  const first = last();
  first.open();
  toApp('background');
  expect(first.closed).toBe(true);
  first.frame({ type: 'put' });
  jest.advanceTimersByTime(60_000);
  expect(FakeSocket.all).toHaveLength(1);
  toApp('active');
  expect(FakeSocket.all).toHaveLength(2);
  last().open();
  last().frame({ type: 'start' });
  expect(log).toEqual([{ type: 'start' }]);
});

it('delivers nothing after close(), from an open socket or a waiting one', () => {
  const { log, feed } = begin();
  const first = last();
  first.open();
  feed.close();
  expect(first.closed).toBe(true);
  first.frame({ type: 'put' });
  first.drop(4423);
  const other = begin();
  last().drop();
  other.feed.close();
  jest.advanceTimersByTime(60_000);
  expect(FakeSocket.all).toHaveLength(2);
  expect([log, other.log]).toEqual([[], []]);
  expect(removeApp).toHaveBeenCalledTimes(2);
});

describe('a TeamAI without this path', () => {
  it('ends with 0 after three silent closes with an answer before each', () => {
    const { log } = begin();
    refuse(2, true);
    expect(log).toEqual([]);
    refuse(1, true);
    toApp('active');
    jest.advanceTimersByTime(60_000);
    expect(log).toEqual(['closed 0']);
    expect(FakeSocket.all).toHaveLength(3);
    expect(reportFailure).not.toHaveBeenCalled();
    expect(removeApp).toHaveBeenCalledTimes(1);
  });
  it('a socket that opened but said nothing counts too', () => {
    const { log } = begin();
    last().open();
    refuse(1, true);
    last().open();
    refuse(2, true);
    expect(log).toEqual(['closed 0']);
  });
  it('a restart behind a proxy that answers 502 ends nothing, and the conversation comes after it', () => {
    setUnreachable(false); // the proxy's answer keeps it so
    noteAnswer(); // from before the feed was opened
    const { log } = begin();
    refuse(6, false);
    last().open();
    last().frame({ type: 'start' });
    expect(log).toEqual([{ type: 'start' }]);
  });
  it('many answers between two closes count once, and closes without one are passed over', () => {
    const { log } = begin();
    noteAnswer();
    noteAnswer();
    noteAnswer();
    refuse(4, false);
    refuse(1, true);
    refuse(3, false);
    expect(log).toEqual([]);
    refuse(1, true);
    expect(log).toEqual(['closed 0']);
  });
  it('a feed that ever got a frame keeps trying', () => {
    const { log } = begin();
    last().open();
    last().frame({ type: 'start' });
    refuse(6, true);
    expect(log).toEqual([{ type: 'start' }]);
    expect(FakeSocket.all).toHaveLength(7);
  });
});
