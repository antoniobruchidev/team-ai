import { AppState } from 'react-native';
import { connect, type FeedHandlers } from './terminalFeed';

const mockUrl = { signedOut: false };
jest.mock('./api', () => {
  const actual = jest.requireActual('./api');
  return {
    ApiError: actual.ApiError,
    socketUrl: (path: string, opts: { unlock?: boolean } = {}) => {
      if (mockUrl.signedOut) throw new actual.ApiError(401, null, 'Not signed in');
      return {
        url: `wss://100.64.0.1:7443${path}?token=tok${opts.unlock ? '&unlock=u' : ''}`,
        headers: { 'User-Agent': 'TeamAI-App/1.0 (Android)' },
      };
    },
  };
});
jest.mock('./authSignal', () => ({ reportFailure: jest.fn() }));
import { reportFailure } from './authSignal';
import { gateOf } from './gate';
const needsGate = (e: unknown) => gateOf(e) !== null;

class FakeSocket {
  static all: FakeSocket[] = [];
  binaryType = 'blob';
  readyState = 0;
  sent: unknown[] = [];
  closed = false;
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: unknown }) => void) | null = null;
  onclose: ((e: { code: number }) => void) | null = null;
  onerror: (() => void) | null = null;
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
  text(s: string) {
    this.onmessage?.({ data: s });
  }
  bytes(...b: number[]) {
    this.onmessage?.({ data: Uint8Array.from(b).buffer });
  }
  drop(code: number) {
    this.readyState = 3;
    this.onclose?.({ code });
  }
}
const last = () => FakeSocket.all[FakeSocket.all.length - 1];

let appListener: ((s: string) => void) | null = null;
const removeApp = jest.fn();

function recorder() {
  const log: unknown[] = [];
  const handlers: FeedHandlers = {
    onSize: (cols, rows) => log.push(['size', cols, rows]),
    onData: (bytes) => log.push(['data', Array.from(bytes)]),
    onReset: () => log.push(['reset']),
    onClosed: (code) => log.push(['closed', code]),
  };
  return { log, handlers };
}

beforeEach(() => {
  jest.useFakeTimers();
  mockUrl.signedOut = false;
  (reportFailure as jest.Mock).mockClear();
  FakeSocket.all = [];
  (global as { WebSocket: unknown }).WebSocket = FakeSocket;
  (AppState as { currentState: string }).currentState = 'active';
  appListener = null;
  removeApp.mockClear();
  jest.spyOn(AppState, 'addEventListener').mockImplementation(((_: string, fn: (s: string) => void) => {
    appListener = fn;
    return { remove: removeApp };
  }) as never);
});
afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

it('opens the socket with the url and headers from socketUrl, as arraybuffer', () => {
  const { handlers } = recorder();
  const feed = connect({ path: '/ws/operator/demo/terminal', unlock: true }, handlers);
  expect(FakeSocket.all).toHaveLength(1);
  expect(last().url).toBe('wss://100.64.0.1:7443/ws/operator/demo/terminal?token=tok&unlock=u');
  expect(last().options.headers['User-Agent']).toBe('TeamAI-App/1.0 (Android)');
  expect(last().binaryType).toBe('arraybuffer');
  feed.close();
});

it('hands the size frame and then the bytes to the handlers in order', () => {
  const { log, handlers } = recorder();
  const feed = connect({ path: '/ws/operator/demo/terminal' }, handlers);
  last().open();
  last().text(JSON.stringify({ size: [120, 40] }));
  last().bytes(104, 105);
  last().bytes(33);
  expect(log).toEqual([
    ['size', 120, 40],
    ['data', [104, 105]],
    ['data', [33]],
  ]);
  feed.close();
});

it('ignores a text frame that is not a size', () => {
  const { log, handlers } = recorder();
  const feed = connect({ path: '/ws/operator/demo/terminal' }, handlers);
  last().open();
  last().text('not json');
  last().text(JSON.stringify({ other: 1 }));
  expect(log).toEqual([]);
  feed.close();
});

it('reconnects after an unclean close with backoff and emits reset first', () => {
  const { log, handlers } = recorder();
  const feed = connect({ path: '/ws/operator/demo/terminal' }, handlers);
  last().open();
  last().bytes(1);
  last().drop(1006);
  expect(FakeSocket.all).toHaveLength(1);
  jest.advanceTimersByTime(999);
  expect(FakeSocket.all).toHaveLength(1);
  jest.advanceTimersByTime(1);
  expect(FakeSocket.all).toHaveLength(2);
  log.length = 0;
  last().open();
  last().text(JSON.stringify({ size: [80, 24] }));
  last().bytes(2);
  expect(log).toEqual([['reset'], ['size', 80, 24], ['data', [2]]]);
  feed.close();
});

it('waits 1, 2, 5, 10 and then 10 s between failed attempts', () => {
  const { handlers } = recorder();
  const feed = connect({ path: '/ws/operator/demo/terminal' }, handlers);
  const waits: number[] = [];
  for (let i = 0; i < 5; i++) {
    const before = FakeSocket.all.length;
    last().drop(1006);
    let waited = 0;
    while (FakeSocket.all.length === before) {
      jest.advanceTimersByTime(500);
      waited += 500;
    }
    waits.push(waited);
  }
  expect(waits).toEqual([1000, 2000, 5000, 10000, 10000]);
  feed.close();
});

it('starts the backoff over once a reconnected socket delivers a frame', () => {
  const { handlers } = recorder();
  const feed = connect({ path: '/ws/operator/demo/terminal' }, handlers);
  last().drop(1006);
  jest.advanceTimersByTime(1000);
  last().drop(1006);
  jest.advanceTimersByTime(2000);
  last().open();
  last().bytes(1);
  last().drop(1006);
  jest.advanceTimersByTime(1000);
  expect(FakeSocket.all).toHaveLength(4);
  feed.close();
});

it.each([4401, 4403, 4404, 4409, 4423])('calls onClosed(%i) and does not reconnect', (code) => {
  const { log, handlers } = recorder();
  connect({ path: '/ws/operator/demo/terminal' }, handlers);
  last().open();
  last().drop(code);
  jest.advanceTimersByTime(60_000);
  expect(FakeSocket.all).toHaveLength(1);
  expect(log).toEqual([['closed', code]]);
});

it('close() closes the socket and stops reconnecting', () => {
  const { log, handlers } = recorder();
  const feed = connect({ path: '/ws/operator/demo/terminal' }, handlers);
  last().open();
  last().drop(1006);
  feed.close();
  jest.advanceTimersByTime(60_000);
  expect(FakeSocket.all).toHaveLength(1);

  const feed2 = connect({ path: '/ws/operator/demo/terminal' }, handlers);
  const sock = last();
  sock.open();
  feed2.close();
  expect(sock.closed).toBe(true);
  sock.drop(1000);
  jest.advanceTimersByTime(60_000);
  expect(FakeSocket.all).toHaveLength(2);
  expect(log).toEqual([]);
  expect(removeApp).toHaveBeenCalledTimes(2);
});

it('ignores send when input is false', () => {
  const { handlers } = recorder();
  const feed = connect({ path: '/ws/operator/demo/terminal' }, handlers);
  last().open();
  feed.send(Uint8Array.of(13));
  expect(last().sent).toEqual([]);
  feed.close();
});

it('sends bytes on an open socket when input is true', () => {
  const { handlers } = recorder();
  const feed = connect({ path: '/ws/shell/abc/terminal', input: true }, handlers);
  feed.send(Uint8Array.of(1)); // not open yet: dropped
  last().open();
  feed.send(Uint8Array.of(13));
  expect(last().sent).toEqual([Uint8Array.of(13)]);
  feed.close();
});

it('closes in the background and reconnects with a reset on return', () => {
  const { log, handlers } = recorder();
  const feed = connect({ path: '/ws/operator/demo/terminal' }, handlers);
  const first = last();
  first.open();
  appListener!('background');
  expect(first.closed).toBe(true);
  first.drop(1001);
  jest.advanceTimersByTime(60_000);
  expect(FakeSocket.all).toHaveLength(1);
  appListener!('active');
  expect(FakeSocket.all).toHaveLength(2);
  last().open();
  expect(log).toEqual([['reset']]);
  feed.close();
});

it('does not connect while the app starts in the background', () => {
  (AppState as { currentState: string }).currentState = 'background';
  const { handlers } = recorder();
  const feed = connect({ path: '/ws/operator/demo/terminal' }, handlers);
  expect(FakeSocket.all).toHaveLength(0);
  appListener!('active');
  expect(FakeSocket.all).toHaveLength(1);
  feed.close();
});

it('cancels a pending retry when the app goes to the background', () => {
  const { handlers } = recorder();
  const feed = connect({ path: '/ws/operator/demo/terminal' }, handlers);
  last().drop(1006);
  appListener!('background');
  jest.advanceTimersByTime(60_000);
  expect(FakeSocket.all).toHaveLength(1);
  appListener!('active');
  expect(FakeSocket.all).toHaveLength(2);
  feed.close();
});

it('stays closed after a refusal even when the app returns to the foreground', () => {
  const { handlers } = recorder();
  connect({ path: '/ws/operator/demo/terminal' }, handlers);
  last().drop(4423);
  appListener!('background');
  appListener!('active');
  expect(FakeSocket.all).toHaveLength(1);
});

it('ignores a size that is not whole numbers from 1 to 1000', () => {
  const { log, handlers } = recorder();
  const feed = connect({ path: '/ws/operator/demo/terminal' }, handlers);
  last().open();
  for (const size of [[0, 24], [80, 1001], [80.5, 24], ['80', 24], [80], [80, 24, 1], null]) {
    last().text(JSON.stringify({ size }));
  }
  last().text(JSON.stringify({ size: [80, 24] }));
  expect(log).toEqual([['size', 80, 24]]);
  feed.close();
});

it('reads input when sending, so it can change without a new socket', () => {
  const { handlers } = recorder();
  let input = false;
  const feed = connect({ path: '/ws/shell/abc/terminal', input: () => input }, handlers);
  last().open();
  feed.send(Uint8Array.of(1));
  input = true;
  feed.send(Uint8Array.of(2));
  expect(last().sent).toEqual([Uint8Array.of(2)]);
  expect(FakeSocket.all).toHaveLength(1);
  feed.close();
});

describe('signed out or refused device', () => {
  it('ends with 4401 and sends the app back through the gate when there is no session', () => {
    mockUrl.signedOut = true;
    const { log, handlers } = recorder();
    expect(() => connect({ path: '/ws/operator/demo/terminal' }, handlers)).not.toThrow();
    expect(FakeSocket.all).toHaveLength(0);
    expect(log).toEqual([['closed', 4401]]);
    expect(reportFailure).toHaveBeenCalledTimes(1);
    expect(needsGate((reportFailure as jest.Mock).mock.calls[0][0])).toBe(true);
  });

  it('ends with 4401 when the session is gone by the time a retry fires', () => {
    const { log, handlers } = recorder();
    connect({ path: '/ws/operator/demo/terminal' }, handlers);
    last().drop(1006);
    mockUrl.signedOut = true;
    expect(() => jest.advanceTimersByTime(1000)).not.toThrow();
    expect(log).toEqual([['closed', 4401]]);
    jest.advanceTimersByTime(60_000);
    expect(FakeSocket.all).toHaveLength(1);
    expect(removeApp).toHaveBeenCalledTimes(1);
  });

  it('ends with 4401 when the socket cannot be created', () => {
    (global as { WebSocket: unknown }).WebSocket = class {
      constructor() {
        throw new Error('bad url');
      }
    };
    const { log, handlers } = recorder();
    expect(() => connect({ path: '/ws/operator/demo/terminal' }, handlers)).not.toThrow();
    expect(log).toEqual([['closed', 4401]]);
  });

  it.each([4401, 4409])('reports a server close %i to the gate', (code) => {
    const { handlers } = recorder();
    connect({ path: '/ws/operator/demo/terminal' }, handlers);
    last().drop(code);
    expect(reportFailure).toHaveBeenCalledTimes(1);
    expect(needsGate((reportFailure as jest.Mock).mock.calls[0][0])).toBe(true);
  });

  it.each([4403, 4404, 4423, 1006])('does not report close %i to the gate', (code) => {
    const { handlers } = recorder();
    const feed = connect({ path: '/ws/operator/demo/terminal' }, handlers);
    last().drop(code);
    expect(reportFailure).not.toHaveBeenCalled();
    feed.close();
  });
});

it('says when the feed is up and when it is down, each once', () => {
  const ups: boolean[] = [];
  const { handlers } = recorder();
  const feed = connect({ path: '/ws/operator/demo/terminal' }, { ...handlers, onUp: (up) => ups.push(up) });
  last().drop(1006); // never opened
  expect(ups).toEqual([]);
  jest.advanceTimersByTime(1000);
  last().open();
  expect(ups).toEqual([true]);
  last().drop(1006);
  expect(ups).toEqual([true, false]);
  jest.advanceTimersByTime(60_000);
  last().open();
  appListener!('background');
  expect(ups).toEqual([true, false, true, false]);
  appListener!('active');
  last().open();
  feed.close();
  expect(ups).toEqual([true, false, true, false, true, false]);
});
