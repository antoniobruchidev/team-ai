import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { FlatList, ScrollView, StyleSheet } from 'react-native';
import { SessionView } from './SessionView';
import { useUi, initialUi } from './stores/ui';
import { connectTranscript } from './transcriptFeed';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const mockTerminal = { mounts: 0, props: {} as { onClosed(code: number): void; onUp(up: boolean): void } };
jest.mock('./TerminalView', () => ({
  TerminalView: (props: typeof mockTerminal.props) => {
    mockTerminal.props = props;
    const { useEffect } = jest.requireActual<typeof import('react')>('react');
    useEffect(() => void (mockTerminal.mounts += 1), []);
    return null;
  },
}));
jest.mock('./transcriptFeed', () => ({ connectTranscript: jest.fn() }));
const mockMarkdown = jest.fn();
jest.mock('./Markdown', () => ({
  Markdown: ({ text }: { text: string }) => {
    mockMarkdown(text);
    return null;
  },
}));
jest.mock('@expo/vector-icons', () => ({ MaterialCommunityIcons: () => null }));
jest.mock('./api', () => ({ api: jest.fn() }));

type Props = Parameters<typeof SessionView>[0];
let feeds: { onFrame(f: unknown): void; onClosed(code: number): void; close: jest.Mock; send: jest.Mock }[];
let renderer: ReactTestRenderer;
const onClosed = jest.fn();
const el = (over: Partial<Props> = {}) => (
  <SessionView
    target={{ kind: 'super' }}
    session={0}
    terminalPath="/t"
    transcriptPath="/c"
    state="busy"
    waiting={false}
    offered={null}
    question={null}
    changedAt={Date.now()}
    onScreen={() => {}}
    onUp={() => {}}
    onAnswered={() => {}}
    onClosed={onClosed}
    {...over}
  />
);
const update = (over: Partial<Props>) => act(() => renderer.update(el(over)));
const frame = (f: object) => act(() => feeds[feeds.length - 1]!.onFrame(f));
const start = (entries: object[], over: object = {}) => ({ type: 'start', epoch: 1, available: true, entries, more: false, trimmed: false, ...over });
const say = (id: string) => ({ id, kind: 'say', at: 1, text: id });
const button = (label: string) =>
  renderer.root.findAll((n: ReactTestInstance) => n.props.accessibilityLabel === label && typeof n.props.onPress === 'function')[0];
const has = (text: string) => renderer.root.findAll((n: ReactTestInstance) => n.props.children === text).length > 0;
const LINE = "The conversation can't be shown here, so this is the terminal";

beforeEach(() => {
  jest.useFakeTimers();
  feeds = [];
  (connectTranscript as jest.Mock).mockReset().mockImplementation((_t, h) => {
    const feed = { ...h, close: jest.fn(), send: jest.fn() };
    feeds.push(feed);
    return feed;
  });
  mockTerminal.mounts = 0;
  mockMarkdown.mockClear();
  onClosed.mockClear();
  useUi.setState(initialUi);
  act(() => {
    renderer = create(el());
  });
});
afterEach(() => {
  act(() => renderer.unmount());
  jest.useRealTimers();
});

it('switching the view remounts neither the terminal nor the conversation', () => {
  frame(start([say('hello')]));
  act(() => button('Terminal')!.props.onPress());
  act(() => button('Conversation')!.props.onPress());
  expect(button('Terminal')).toBeDefined();
  expect(mockTerminal.mounts).toBe(1);
  expect(feeds).toHaveLength(1);
});

it('a new session opens both afresh and keeps what was read', () => {
  frame(start([say('hello')]));
  update({ session: 1 });
  expect(mockTerminal.mounts).toBe(2);
  expect(feeds).toHaveLength(2);
  expect(feeds[0]!.close).toHaveBeenCalled();
  expect(renderer.root.findAll((n) => n.props.text === 'hello')).not.toHaveLength(0);
});

it('a change on the terminal, a tick and a new message draw no old message again', () => {
  act(() => mockTerminal.props.onUp(true));
  frame(start([say('one'), say('two')]));
  mockMarkdown.mockClear();
  update({ changedAt: Date.now() + 1 });
  act(() => jest.advanceTimersByTime(5000));
  expect(mockMarkdown).not.toHaveBeenCalled();
  frame({ type: 'put', epoch: 1, entries: [say('three')] });
  expect(mockMarkdown.mock.calls).toEqual([['three']]);
});

it('a lapsed unlock is told once, whichever sockets say so; a refused conversation only shows the terminal', () => {
  act(() => feeds[0]!.onClosed(4403));
  expect(onClosed).not.toHaveBeenCalled();
  expect(has(LINE)).toBe(true);
  update({ session: 1 });
  act(() => {
    feeds[1]!.onClosed(4423);
    mockTerminal.props.onClosed(4423);
  });
  expect(onClosed.mock.calls).toEqual([[4423]]);
});

it('an agent without a conversation yet: says so first, then shows the terminal, then the conversation', () => {
  frame(start([], { epoch: 0, available: false }));
  expect(has('No messages yet')).toBe(true);
  expect(button('Terminal')).toBeDefined();
  act(() => jest.advanceTimersByTime(3000));
  expect(button('Terminal')).toBeUndefined();
  expect(has(LINE)).toBe(false);
  frame(start([say('hello')]));
  expect(button('Terminal')).toBeDefined();
});

it('the state line goes while the terminal feed is down, and offers the terminal when the screen stands still', () => {
  frame(start([say('hello')]));
  expect(has('Working…')).toBe(false);
  act(() => mockTerminal.props.onUp(true));
  expect(has('Working…')).toBe(true);
  act(() => jest.advanceTimersByTime(11_000));
  expect(has('May be waiting for you')).toBe(true);
  act(() => mockTerminal.props.onUp(false));
  expect(has('May be waiting for you')).toBe(false);
});

it('a menu comes with its question, or with where to read it', () => {
  const offered = [{ key: '1', label: 'Yes' }, { key: '2', label: 'No' }];
  frame(start([say('hello')]));
  update({ offered, question: 'Run it?' });
  expect(has('Run it?')).toBe(true);
  update({ offered, question: null });
  expect(has('Open the terminal to see the question')).toBe(true);
  expect(button('Yes')).toBeDefined();
});

it('an opened step asks for its details, again when it finishes and after a new start', () => {
  const step = (state: string) => ({ id: 's', kind: 'step', at: 1, title: 'Ran: ls', state });
  frame(start([step('running')]));
  act(() => button('Ran: ls')!.props.onPress());
  const { send } = feeds[0]!;
  expect(send.mock.calls).toEqual([[{ step: 's', epoch: 1 }]]);
  frame({ type: 'step', epoch: 1, id: 's', input: 'the input', output: '' });
  expect(has('the input')).toBe(true);
  frame({ type: 'put', epoch: 1, entries: [step('done')] });
  expect(send).toHaveBeenCalledTimes(2);
  frame(start([step('done')]));
  expect(send).toHaveBeenCalledTimes(3);
});

describe('following the newest entry', () => {
  let scrollTo: jest.SpyInstance;
  const list = () => renderer.root.findByType(FlatList).props;
  const scroll = (y: number) =>
    act(() => list().onScroll({ nativeEvent: { contentOffset: { y }, contentSize: { height: 3000 }, layoutMeasurement: { height: 500 } } }));
  const grow = () => act(() => list().onContentSizeChange(300, 3000));
  beforeEach(() => {
    scrollTo = jest.spyOn(FlatList.prototype, 'scrollToOffset').mockImplementation(() => {});
    frame(start([say('hello')]));
    act(() => list().onLayout({ nativeEvent: { layout: { height: 500 } } }));
    scrollTo.mockClear();
  });
  afterEach(() => scrollTo.mockRestore());
  const drag = (y: number) => {
    act(() => list().onScrollBeginDrag());
    scroll(y);
  };
  const release = () => {
    act(() => list().onScrollEndDrag());
    act(() => jest.advanceTimersByTime(200));
  };

  it('goes back to it after each of a burst of entries, without animation', () => {
    for (const y of [300, 620]) {
      scroll(y); // the list moved itself to keep its place
      grow();
      expect(scrollTo).toHaveBeenLastCalledWith({ offset: 0, animated: false });
      scrollTo.mockClear();
    }
    expect(button('Jump to the latest')).toBeUndefined();
  });

  it('never under the owner\'s finger, nor while the list still rolls', () => {
    drag(30);
    grow();
    act(() => list().onScrollEndDrag());
    act(() => list().onMomentumScrollBegin());
    act(() => jest.advanceTimersByTime(200));
    scroll(40);
    grow();
    expect(scrollTo).not.toHaveBeenCalled();
    act(() => list().onMomentumScrollEnd());
    grow();
    expect(scrollTo).toHaveBeenCalled();
  });

  it('not while the owner reads further up, until they jump to the latest', () => {
    drag(900);
    release();
    grow();
    scroll(1200);
    expect(scrollTo).not.toHaveBeenCalled();
    act(() => button('Jump to the latest')!.props.onPress());
    expect(scrollTo).toHaveBeenCalledWith({ offset: 0, animated: false });
    expect(button('Jump to the latest')).toBeUndefined();
  });
});

it('every choice and Esc can be scrolled to', () => {
  const offered = Array.from({ length: 9 }, (_, i) => ({ key: `${i + 1}`, label: `Choice ${i + 1}` }));
  frame(start([say('hello')]));
  update({ offered, question: 'Which?' });
  const boxes = renderer.root.findAllByType(ScrollView).filter((box) => box.findAll((n) => n.props.accessibilityLabel === 'Esc').length > 0);
  expect(boxes).toHaveLength(1);
  expect(boxes[0]!.findAll((n) => n.props.accessibilityLabel === 'Choice 1')).not.toHaveLength(0);
});

it('the line about the conversation stands above the terminal, not over it', () => {
  act(() => feeds[0]!.onClosed(0));
  const line = renderer.root.findAll((n) => n.props.children === LINE && typeof n.props.onLayout === 'function')[0]!;
  act(() => line.props.onLayout({ nativeEvent: { layout: { height: 31 } } }));
  const insets = renderer.root.findAll((n) => StyleSheet.flatten(n.props.style)?.top === 31);
  expect(insets.some((n) => n.findAll((m) => m.props.path === '/t').length > 0)).toBe(true);
});
