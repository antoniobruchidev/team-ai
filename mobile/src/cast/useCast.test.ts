import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { useCast } from './useCast';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let mockAppId = 'ABCD1234';
jest.mock('expo-constants', () => ({
  __esModule: true,
  default: {
    get expoConfig() {
      return { extra: { castReceiverAppId: mockAppId } };
    },
  },
}));

jest.mock('react-native-google-cast', () => {
  const { useSyncExternalStore } = jest.requireActual('react');
  let session: unknown = null;
  const subs = new Set<() => void>();
  return {
    __esModule: true,
    CastButton: () => null,
    useCastSession: () =>
      useSyncExternalStore(
        (cb: () => void) => {
          subs.add(cb);
          return () => subs.delete(cb);
        },
        () => session,
      ),
    mockSetSession: (s: unknown) => {
      session = s;
      subs.forEach((cb) => cb());
    },
  };
});

const mockAwake: string[] = [];
jest.mock('expo-keep-awake', () => ({
  activateKeepAwakeAsync: jest.fn(async (tag: string) => void mockAwake.push(`on ${tag}`)),
  deactivateKeepAwake: jest.fn(async (tag: string) => void mockAwake.push(`off ${tag}`)),
}));

const mockLog: string[] = [];
let mockTokens = 0;
let mockIssueFailures = 0; // the next this many token issues fail
jest.mock('@/api', () => ({
  api: jest.fn(async (path: string, init: { method?: string; json?: { slug?: string; token?: string } }) => {
    if (path === '/api/cast/token' && init.method === 'POST') {
      mockLog.push(`issue ${init.json?.slug}`);
      if (mockIssueFailures > 0) {
        mockIssueFailures--;
        throw new Error('TeamAI could not issue a token');
      }
      return { token: `t${++mockTokens}`, expires_in: 600 };
    }
    if (path === '/api/cast/token' && init.method === 'DELETE') {
      mockLog.push(`revoke ${init.json?.token}`);
      return undefined;
    }
    throw new Error(`unexpected ${path}`);
  }),
  socketUrl: (path: string) => ({ url: `wss://teamai.example${path}`, headers: {} }),
}));

jest.mock('@/stores/workflows', () => {
  const { create: createStore } = jest.requireActual('zustand');
  return { useWorkflows: createStore(() => ({ slug: 'a' as string | null })) };
});

jest.mock('@/stores/prefs', () => {
  const { create: createStore } = jest.requireActual('zustand');
  return { usePrefs: createStore(() => ({ tvAddress: null as string | null })) };
});

const { mockSetSession } = jest.requireMock('react-native-google-cast') as { mockSetSession: (s: unknown) => void };
const { useWorkflows } = jest.requireMock('@/stores/workflows') as {
  useWorkflows: { setState: (s: { slug: string | null }) => void };
};
const { usePrefs } = jest.requireMock('@/stores/prefs') as {
  usePrefs: { setState: (s: { tvAddress: string | null }) => void };
};

class FakeSocket {
  static all: FakeSocket[] = [];
  onmessage: ((e: { data: unknown }) => void) | null = null;
  onclose: ((e: { code?: number }) => void) | null = null;
  closed = false;
  path: string;
  constructor(url: string) {
    this.path = url.replace('wss://teamai.example', '');
    mockLog.push(`open ${this.path}`);
    FakeSocket.all.push(this);
  }
  close() {
    this.closed = true;
    mockLog.push(`close ${this.path}`);
  }
}

function fakeSession() {
  const sent: string[] = [];
  let listener: ((m: unknown) => void) | null = null;
  const channel = {
    sendMessage: jest.fn(async (m: string) => void sent.push(m)),
    onMessage: jest.fn((l: (m: unknown) => void) => void (listener = l)),
    offMessage: jest.fn(),
    remove: jest.fn(async () => undefined),
  };
  const session = { addChannel: jest.fn(async (_ns: string) => channel) };
  /** The control messages the phone sent (relay chunks left out). */
  const control = () => sent.map((m) => JSON.parse(m)).filter((m) => m.type !== 'chunk');
  return { session, channel, sent, control, fromTv: (m: unknown) => listener?.(m) };
}

const flush = () =>
  act(async () => {
    for (let i = 0; i < 20; i++) await Promise.resolve();
  });

let result: ReturnType<typeof useCast>;
let renderer: ReactTestRenderer | null = null;
function Probe() {
  result = useCast();
  return null;
}
async function mount() {
  await act(async () => {
    renderer = create(createElement(Probe));
  });
}

beforeEach(() => {
  mockAppId = 'ABCD1234';
  mockLog.length = 0;
  mockAwake.length = 0;
  mockTokens = 0;
  mockIssueFailures = 0;
  FakeSocket.all = [];
  (globalThis as { WebSocket?: unknown }).WebSocket = FakeSocket;
  mockSetSession(null);
  useWorkflows.setState({ slug: 'a' });
  usePrefs.setState({ tvAddress: null });
});

afterEach(async () => {
  await act(async () => renderer?.unmount());
  renderer = null;
  mockSetSession(null);
});

test('hidden and idle when the receiver app id is empty', async () => {
  mockAppId = '';
  const cast = fakeSession();
  await mount();
  expect(result).toEqual({ available: false, casting: false });
  await act(async () => mockSetSession(cast.session));
  await flush();
  expect(cast.session.addChannel).not.toHaveBeenCalled();
  expect(result.casting).toBe(false);
});

test('a session with no TV address tells the TV to take the relay and relays the picked workflow', async () => {
  const cast = fakeSession();
  await mount();
  expect(result).toEqual({ available: true, casting: false });
  await act(async () => mockSetSession(cast.session));
  await flush();
  expect(cast.session.addChannel).toHaveBeenCalledWith('urn:x-cast:dev.teamai.tv');
  expect(cast.control()).toEqual([{ type: 'relay', v: 1 }]);
  expect(mockLog).toEqual(['issue a', 'open /ws/tv?tv=t1&media=inline']);
  expect(result.casting).toBe(true);
  FakeSocket.all[0].onmessage?.({ data: '{"type":"hello","slug":"a"}' });
  await flush();
  expect(cast.sent).toHaveLength(2); // the relay message, then the feed message as a chunk
});

test('messages go to the TV one at a time, in order, and a failed one is logged without stopping the rest', async () => {
  const cast = fakeSession();
  const pending: (() => void)[] = [];
  let inFlight = 0;
  let most = 0;
  let calls = 0;
  cast.channel.sendMessage.mockImplementation(async (m: string) => {
    const n = ++calls;
    inFlight++;
    most = Math.max(most, inFlight);
    await new Promise<void>((resolve) => pending.push(resolve));
    inFlight--;
    if (n === 2) throw new Error('send failed');
    cast.sent.push(m);
  });
  const warn = jest.spyOn(console, 'warn').mockImplementation(() => undefined);
  await mount();
  await act(async () => mockSetSession(cast.session));
  await flush();
  const big = JSON.stringify({ type: 'snapshot', v: 1, pad: 'x'.repeat(150_000) }); // three chunks
  FakeSocket.all[0].onmessage?.({ data: big });
  for (let i = 0; i < 10 && pending.length; i++) {
    await act(async () => pending.shift()!());
    await flush();
  }
  expect(most).toBe(1);
  expect(calls).toBe(4); // the relay message, then three chunks
  expect(cast.sent.map((m) => JSON.parse(m).i ?? 'relay')).toEqual(['relay', 1, 2]);
  expect(warn).toHaveBeenCalledWith('Cast: a message to the TV was not sent', expect.any(Error));
  warn.mockRestore();
});

test('with a TV address the TV is sent there with a token, and nothing is relayed', async () => {
  usePrefs.setState({ tvAddress: 'https://teamai.example.com' });
  const cast = fakeSession();
  await mount();
  await act(async () => mockSetSession(cast.session));
  await flush();
  expect(cast.control()).toEqual([{ type: 'direct', v: 1, base: 'teamai.example.com', token: 't1' }]);
  expect(mockLog).toEqual(['issue a']);
});

test('picking another workflow switches the relay to it', async () => {
  const cast = fakeSession();
  await mount();
  await act(async () => mockSetSession(cast.session));
  await flush();
  mockLog.length = 0;
  await act(async () => useWorkflows.setState({ slug: 'b' }));
  await flush();
  expect(mockLog).toEqual(['close /ws/tv?tv=t1&media=inline', 'revoke t1', 'issue b', 'open /ws/tv?tv=t2&media=inline']);
  expect(cast.control()).toEqual([{ type: 'relay', v: 1 }]);
});

test('the session ending stops the relay and revokes its token', async () => {
  const cast = fakeSession();
  await mount();
  await act(async () => mockSetSession(cast.session));
  await flush();
  mockLog.length = 0;
  await act(async () => mockSetSession(null));
  await flush();
  expect(mockLog).toEqual(['close /ws/tv?tv=t1&media=inline', 'revoke t1']);
  expect(cast.channel.remove).toHaveBeenCalled();
  expect(result.casting).toBe(false);
});

test('direct_failed from the TV drops the direct link and moves to the relay', async () => {
  usePrefs.setState({ tvAddress: 'https://teamai.example.com' });
  const cast = fakeSession();
  await mount();
  await act(async () => mockSetSession(cast.session));
  await flush();
  mockLog.length = 0;
  await act(async () => cast.fromTv('{"type":"direct_failed"}'));
  await flush();
  expect(mockLog).toEqual(['revoke t1', 'issue a', 'open /ws/tv?tv=t2&media=inline']);
  expect(cast.control()).toEqual([{ type: 'direct', v: 1, base: 'teamai.example.com', token: 't1' }, { type: 'relay', v: 1 }]);
});

test('a refused relay token is replaced once; a second refusal in a row ends the relay', async () => {
  const warn = jest.spyOn(console, 'warn').mockImplementation(() => undefined);
  const cast = fakeSession();
  await mount();
  await act(async () => mockSetSession(cast.session));
  await flush();
  mockLog.length = 0;
  await act(async () => FakeSocket.all[0].onclose?.({ code: 4401 }));
  await flush();
  expect(mockLog).toEqual(['revoke t1', 'issue a', 'open /ws/tv?tv=t2&media=inline']);
  mockLog.length = 0;
  await act(async () => FakeSocket.all[1].onclose?.({ code: 4401 }));
  await flush();
  expect(mockLog).toEqual([]);
  expect(warn).toHaveBeenCalledTimes(1);
  warn.mockRestore();
});

test('a refusal after the feed flowed again counts as a first one', async () => {
  const cast = fakeSession();
  await mount();
  await act(async () => mockSetSession(cast.session));
  await flush();
  await act(async () => FakeSocket.all[0].onclose?.({ code: 4401 }));
  await flush();
  FakeSocket.all[1].onmessage?.({ data: '{"type":"keepalive"}' });
  mockLog.length = 0;
  await act(async () => FakeSocket.all[1].onclose?.({ code: 4401 }));
  await flush();
  expect(mockLog).toEqual(['revoke t2', 'issue a', 'open /ws/tv?tv=t3&media=inline']);
});

test('direct_refused from the TV issues a fresh token once; a second refusal in a row moves to the relay', async () => {
  usePrefs.setState({ tvAddress: 'https://teamai.example.com' });
  const cast = fakeSession();
  await mount();
  await act(async () => mockSetSession(cast.session));
  await flush();
  mockLog.length = 0;
  await act(async () => cast.fromTv('{"type":"direct_refused","v":1}'));
  await flush();
  expect(mockLog).toEqual(['issue a']); // the refused t1 is revoked only after the TV has t2
  expect(cast.control().at(-1)).toEqual({ type: 'direct', v: 1, base: 'teamai.example.com', token: 't2' });
  mockLog.length = 0;
  await act(async () => cast.fromTv('{"type":"direct_refused"}'));
  await flush();
  // leaving direct revokes at once, the token still waiting for its delayed revoke too
  expect(mockLog).toEqual(['revoke t1', 'revoke t2', 'issue a', 'open /ws/tv?tv=t3&media=inline']);
  expect(cast.control().at(-1)).toEqual({ type: 'relay', v: 1 });
});

test('a direct refusal after another workflow was picked counts as a first one', async () => {
  usePrefs.setState({ tvAddress: 'https://teamai.example.com' });
  const cast = fakeSession();
  await mount();
  await act(async () => mockSetSession(cast.session));
  await flush();
  await act(async () => cast.fromTv('{"type":"direct_refused","v":1}'));
  await flush();
  await act(async () => useWorkflows.setState({ slug: 'b' }));
  await flush();
  mockLog.length = 0;
  await act(async () => cast.fromTv('{"type":"direct_refused","v":1}'));
  await flush();
  expect(mockLog).toEqual(['issue b']);
  expect(cast.control().at(-1)).toEqual({ type: 'direct', v: 1, base: 'teamai.example.com', token: 't4' });
});

test('a direct switch to another workflow that cannot get a token falls back to the relay', async () => {
  const warn = jest.spyOn(console, 'warn').mockImplementation(() => undefined);
  usePrefs.setState({ tvAddress: 'https://teamai.example.com' });
  const cast = fakeSession();
  await mount();
  await act(async () => mockSetSession(cast.session));
  await flush();
  mockLog.length = 0;
  mockIssueFailures = 1;
  await act(async () => useWorkflows.setState({ slug: 'b' }));
  await flush();
  // the TV must not keep showing the old workflow: t1 is revoked and the relay carries b
  expect(mockLog).toEqual(['issue b', 'revoke t1', 'issue b', 'open /ws/tv?tv=t2&media=inline']);
  expect(cast.control().at(-1)).toEqual({ type: 'relay', v: 1 });
  warn.mockRestore();
});

test('a direct refusal whose fresh token cannot be issued falls back to the relay', async () => {
  const warn = jest.spyOn(console, 'warn').mockImplementation(() => undefined);
  usePrefs.setState({ tvAddress: 'https://teamai.example.com' });
  const cast = fakeSession();
  await mount();
  await act(async () => mockSetSession(cast.session));
  await flush();
  mockLog.length = 0;
  mockIssueFailures = 1;
  await act(async () => cast.fromTv('{"type":"direct_refused","v":1}'));
  await flush();
  // the TV reports no second refusal, so waiting for one would leave it dark
  expect(mockLog).toEqual(['issue a', 'revoke t1', 'issue a', 'open /ws/tv?tv=t2&media=inline']);
  expect(cast.control().at(-1)).toEqual({ type: 'relay', v: 1 });
  warn.mockRestore();
});

test('the screen stays on while the phone relays, and goes off when the session ends', async () => {
  const cast = fakeSession();
  await mount();
  await act(async () => mockSetSession(cast.session));
  await flush();
  expect(mockAwake).toEqual(['on tv-relay']);
  await act(async () => mockSetSession(null));
  await flush();
  expect(mockAwake).toEqual(['on tv-relay', 'off tv-relay']);
});

test('in direct mode the screen may turn off; a fall back to the relay keeps it on', async () => {
  usePrefs.setState({ tvAddress: 'https://teamai.example.com' });
  const cast = fakeSession();
  await mount();
  await act(async () => mockSetSession(cast.session));
  await flush();
  expect(mockAwake).toEqual([]);
  await act(async () => cast.fromTv(JSON.stringify({ type: 'direct_failed', v: 1 })));
  await flush();
  expect(mockAwake).toEqual(['on tv-relay']);
});
