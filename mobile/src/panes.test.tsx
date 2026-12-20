import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { api } from './api';
import { OperatorPane } from './OperatorPane';
import { useOperatorStatus } from './stores/operator';
import { initialSuperStatus, useSuperStatus } from './stores/superStatus';
import { initialUi, useUi } from './stores/ui';
import { SuperPane } from './SuperPane';
import { setUnlock } from './unlockToken';

// The panes with the real terminal view: only the web page and the sockets are played.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const mockPage = { onMessage: (_e: unknown) => {}, turn: 0 };
jest.mock('react-native-webview', () => {
  const { useImperativeHandle } = jest.requireActual<typeof import('react')>('react');
  return {
    WebView: ({ ref, onMessage }: { ref: never; onMessage: typeof mockPage.onMessage }) => {
      mockPage.onMessage = onMessage;
      useImperativeHandle(ref, () => ({
        injectJavaScript(script: string) {
          const page = { __teamaiTerminal: (m: { type: string; turn: number }) => void (m.type === 'reset' && (mockPage.turn = m.turn)) };
          new Function('window', script)(page);
        },
      }));
      return null;
    },
  };
});
type Handlers = Parameters<typeof import('./terminalFeed').connect>[1];
const mockFeed = { current: null as unknown as Handlers };
jest.mock('./terminalFeed', () => ({
  connect: (_t: unknown, handlers: Handlers) => {
    mockFeed.current = handlers;
    return { send: () => {}, close: () => handlers.onUp?.(false) }; // as the real one
  },
}));
jest.mock('./transcriptFeed', () => ({ connectTranscript: () => ({ close: () => {}, send: () => {} }) }));
jest.mock('@expo/vector-icons', () => ({ MaterialCommunityIcons: () => null }));
jest.mock('./api', () => ({ ...jest.requireActual('./api'), api: jest.fn() }));
const mockApi = api as jest.Mock;

let renderer: ReactTestRenderer;
const post = (message: object) => act(() => mockPage.onMessage({ nativeEvent: { data: JSON.stringify(message) } }));
const ready = () => post({ type: 'ready' });
const up = (again = false) =>
  act(() => {
    if (again) mockFeed.current.onReset();
    mockFeed.current.onUp?.(true);
    jest.advanceTimersByTime(20); // one frame: the page has the reset
  });
const down = () => act(() => mockFeed.current.onUp?.(false));
const MENU = ['─'.repeat(40), ' Run it?', ' ❯ 1. Yes', '   2. No'];
const screen = (lines = MENU, turn = mockPage.turn) => post({ type: 'screen', turn, lines });
const yes = () => renderer.root.findAll((n: ReactTestInstance) => n.props.accessibilityLabel === 'Yes' && typeof n.props.onPress === 'function')[0];
const settle = () => act(() => jest.advanceTimersByTime(400));
const keys = () => mockApi.mock.calls.filter(([path]) => String(path).endsWith('/key'));
const flush = () => act(async () => void (await Promise.resolve()));
/** A fresh menu: there, but not awake until it settled. */
const expectFresh = () => {
  expect(yes()!.props.disabled).toBe(true);
  settle();
  expect(yes()!.props.disabled).toBe(false);
};

beforeEach(() => {
  jest.useFakeTimers();
  mockApi.mockReset().mockResolvedValue({ agent: 'claude_code', state: 'busy' });
  useUi.setState(initialUi);
});
afterEach(() => {
  act(() => renderer.unmount());
  setUnlock(null);
  useSuperStatus.setState(initialSuperStatus);
  jest.useRealTimers();
});

describe("the Operator's pane", () => {
  beforeEach(async () => {
    act(() => {
      renderer = create(<OperatorPane slug="a" />);
    });
    await flush();
    ready();
    up();
    screen();
    settle();
    expect(yes()!.props.disabled).toBe(false);
  });

  it('a dropped socket takes the buttons away; the same menu read again gets fresh ones', () => {
    down();
    expect(yes()).toBeUndefined();
    up(true);
    expect(yes()).toBeUndefined();
    screen();
    expectFresh();
    expect(keys()).toEqual([]);
  });

  it('a screen the page sent before it had the reset does not count', () => {
    const old = mockPage.turn;
    down();
    up(true);
    screen(MENU, old);
    expect(yes()).toBeUndefined();
    screen(['nothing asked']);
    expect(yes()).toBeUndefined();
  });

  it('Stop then Start: nothing is offered before the new screen is read', () => {
    act(() => useOperatorStatus.setState({ running: false, state: 'stopped' }));
    act(() => useOperatorStatus.setState({ running: true, state: 'busy' }));
    expect(yes()).toBeUndefined();
    ready();
    up();
    expect(yes()).toBeUndefined();
    screen();
    expectFresh();
  });
});

it("Super's pane: after a lapse and an unlock nothing is offered before the new screen is read", () => {
  setUnlock('one');
  useSuperStatus.setState({ running: true, state: 'busy', loaded: true });
  useUi.setState({ superOpen: true });
  act(() => {
    renderer = create(<SuperPane />);
  });
  ready();
  up();
  screen();
  settle();
  expect(yes()).toBeDefined();
  act(() => {
    mockFeed.current.onUp?.(false);
    mockFeed.current.onClosed(4423);
  });
  expect(yes()).toBeUndefined();
  act(() => setUnlock('two'));
  expect(yes()).toBeUndefined();
  ready();
  up();
  screen();
  expectFresh();
});
