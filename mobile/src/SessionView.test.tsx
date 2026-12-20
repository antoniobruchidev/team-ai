import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { FlatList, ScrollView, StyleSheet } from 'react-native';
import { api } from './api';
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
jest.mock('./authSignal', () => ({ reportFailure: jest.fn() }));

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
const TOO_OLD = 'Update TeamAI on your computer to see the conversation here.';
const UNREADABLE = "This agent's conversation can't be read, so here is its terminal.";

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

describe('the line says why there is no conversation', () => {
  const lines = () => [LINE, TOO_OLD, UNREADABLE].filter(has);
  const giveUp = () => act(() => feeds[feeds.length - 1]!.onClosed(0));
  it('a TeamAI that shows the terminal but never had a conversation is too old', () => {
    act(() => mockTerminal.props.onUp(true));
    giveUp();
    expect(lines()).toEqual([TOO_OLD]);
    act(() => mockTerminal.props.onUp(false));
    expect(lines()).toEqual([TOO_OLD]);
    update({ session: 1 });
    expect(lines()).toEqual([]);
  });
  it('a list that says it is broken cannot be read', () => {
    act(() => mockTerminal.props.onUp(true));
    frame(start([], { epoch: 3, available: false }));
    expect(lines()).toEqual([UNREADABLE]);
  });
  it('a lost connection never says to update: not while the terminal is down too', () => {
    act(() => jest.advanceTimersByTime(10_000));
    expect(lines()).toEqual([]);
    giveUp();
    act(() => mockTerminal.props.onUp(true));
    expect(lines()).toEqual([LINE]);
  });
  it('nor once a conversation was read, whatever came of it', () => {
    act(() => mockTerminal.props.onUp(true));
    frame(start([say('hello')]));
    update({ session: 1 });
    act(() => mockTerminal.props.onUp(true));
    giveUp();
    expect(lines()).toEqual([LINE]);
  });
});

it('a very long text is cut, and a tap shows all of it', () => {
  const shown = (text: string) => renderer.root.findAll((n) => n.props.children === text || n.props.text === text).length > 0;
  const kinds = [
    ['say', 20_000],
    ['owner', 20_000],
    ['question', 20_000],
    ['event', 1_000],
    ['note', 1_000],
  ] as const;
  for (const [kind, limit] of kinds) {
    const of = (text: string, over: object = {}) => start([{ id: 'x', kind, at: 1, text, answer: '', ...over }], { epoch: limit + kind.length });
    const fits = 'a'.repeat(limit);
    frame(of(fits));
    expect(shown(fits)).toBe(true);
    expect(button('Show all')).toBeUndefined();
    const long = `${fits} and the end`;
    frame(of(long));
    expect(shown(long)).toBe(false);
    expect(shown(`${fits}…`)).toBe(true);
    act(() => button('Show all')!.props.onPress());
    expect(shown(long)).toBe(true);
    act(() => button('Show less')!.props.onPress());
    expect(shown(long)).toBe(false);
    frame(start([]));
  }
  const answer = `${'b'.repeat(20_000)} and the end`;
  frame(start([{ id: 'x', kind: 'question', at: 1, text: 'Which?', answer }], { epoch: 9 }));
  expect(shown(answer)).toBe(false);
  act(() => button('Show all')!.props.onPress());
  expect(shown(answer)).toBe(true);
});

it('a refused step on its own says so', () => {
  frame(start([{ id: 's', kind: 'step', at: 1, title: 'Ran: ls', state: 'refused' }]));
  expect(has('(1 refused)')).toBe(true);
});

it('a step says whether it never had details or they are no longer kept', () => {
  frame(start([{ id: 's', kind: 'step', at: 1, title: 'Ran: ls', state: 'done' }]));
  act(() => button('Ran: ls')!.props.onPress());
  frame({ type: 'step', epoch: 1, id: 's', input: '', output: '' });
  expect(has('No details')).toBe(true);
  frame({ type: 'step', epoch: 1, id: 's', input: '', output: '', dropped: true });
  expect(has('Details no longer kept')).toBe(true);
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
  let height = 3000;
  const list = () => renderer.root.findByType(FlatList).props;
  const at = (y: number) => ({ nativeEvent: { contentOffset: { y }, contentSize: { height }, layoutMeasurement: { height: 500 } } });
  const scroll = (y: number) => act(() => list().onScroll(at(y)));
  const measure = () => act(() => list().onContentSizeChange(300, height));
  const wait = (ms: number) => act(() => jest.advanceTimersByTime(ms));
  const jump = () => button('Jump to the latest');
  beforeEach(() => {
    height = 3000;
    scrollTo = jest.spyOn(FlatList.prototype, 'scrollToOffset').mockImplementation(() => {});
    frame(start([say('hello')]));
    act(() => list().onLayout({ nativeEvent: { layout: { height: 500 } } }));
    measure();
    scroll(0);
    wait(1000);
    scrollTo.mockClear();
  });
  afterEach(() => scrollTo.mockRestore());
  const drag = (y: number) => {
    act(() => list().onScrollBeginDrag(at(0)));
    scroll(y);
  };

  it('goes back to it after each of a burst of entries, without animation', () => {
    for (let i = 0; i < 3; i++) {
      height += 300;
      measure();
      expect(scrollTo).toHaveBeenCalledTimes(1);
      scroll(300); // the list moved itself to keep its place, after it was sent back
      expect(scrollTo).toHaveBeenCalledTimes(2);
      expect(scrollTo).toHaveBeenLastCalledWith({ offset: 0, animated: false });
      scrollTo.mockClear();
    }
    expect(jump()).toBeUndefined();
  });

  it("never under the owner's finger, nor while the list still rolls", () => {
    drag(30);
    height += 300;
    measure();
    act(() => list().onScrollEndDrag(at(30)));
    act(() => list().onMomentumScrollBegin(at(30)));
    wait(400);
    height += 300;
    measure();
    expect(scrollTo).not.toHaveBeenCalled();
    act(() => list().onMomentumScrollEnd(at(20)));
    height += 300;
    measure();
    expect(scrollTo).toHaveBeenCalledTimes(1);
  });

  it('resumes when a fling ends at it, though the last scroll event told another place', () => {
    drag(900);
    act(() => list().onScrollEndDrag(at(900)));
    act(() => list().onMomentumScrollBegin(at(900)));
    scroll(90);
    expect(jump()).toBeDefined();
    act(() => list().onMomentumScrollEnd(at(0)));
    expect(jump()).toBeUndefined();
    height += 300;
    measure();
    expect(scrollTo).toHaveBeenCalledTimes(1);
  });

  it('a scroll without a finger, as a screen reader does it, is left alone', () => {
    scroll(400);
    expect(scrollTo).not.toHaveBeenCalled();
    expect(jump()).toBeDefined();
    height += 300;
    measure();
    expect(scrollTo).not.toHaveBeenCalled();
    act(() => jump()!.props.onPress());
    expect(scrollTo).toHaveBeenCalledWith({ offset: 0, animated: false });
    expect(jump()).toBeUndefined();
  });

  it('no list scroll of its own that could pass for the owner is left to React Native', () => {
    expect(list().maintainVisibleContentPosition).toEqual({ minIndexForVisible: 0 });
    expect(list().scrollEventThrottle).toBeLessThan(17); // Android drops scroll events from 17 on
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


describe('a question the agent does not wait on', () => {
  const asking = (id = 'q') => ({ id, kind: 'say', at: 1, text: 'Red or Blue?', ask: { title: 'Which colour?', options: ['Red', 'Blue'] } });
  const sent = api as jest.Mock;
  const operator = { target: { kind: 'operator', slug: 'my flow' } as const };
  const settle = () => act(() => jest.advanceTimersByTime(1000));
  const tap = (label: string) => act(async () => button(label)!.props.onPress());
  beforeEach(() => {
    sent.mockReset().mockResolvedValue({});
    update(operator);
    frame(start([asking()]));
    settle();
  });

  it('a tap sends the choice as the owner\'s message, once, and the buttons go', async () => {
    expect(has('Which colour?')).toBe(true);
    expect(button('Esc')).toBeUndefined();
    await tap('Blue');
    expect(sent.mock.calls).toEqual([['/api/workflows/my%20flow/operator/text', { method: 'POST', json: { text: 'Blue' }, unlock: false }]]);
    expect(button('Blue')).toBeUndefined();
  });

  it('a failed send keeps the buttons and says why', async () => {
    sent.mockRejectedValue(new Error('the operator is not running'));
    await tap('Red');
    expect(has('the operator is not running')).toBe(true);
    expect(button('Red')).toBeDefined();
  });

  it('Not now puts this question away, not the next', async () => {
    await tap('Not now');
    expect(sent).not.toHaveBeenCalled();
    expect(button('Red')).toBeUndefined();
    frame({ type: 'put', epoch: 1, entries: [asking('r')] });
    expect(button('Red')).toBeDefined();
  });

  it('an answer given elsewhere, the terminal and a menu on the screen each take the buttons away', () => {
    update({ ...operator, offered: [{ key: '1', label: 'Yes' }] });
    expect(button('Red')).toBeUndefined();
    update(operator);
    act(() => button('Terminal')!.props.onPress());
    expect(button('Red')).toBeUndefined();
    act(() => button('Conversation')!.props.onPress());
    expect(button('Red')).toBeDefined();
    frame({ type: 'put', epoch: 1, entries: [{ id: 'o', kind: 'owner', at: 2, text: 'Red' }] });
    expect(button('Red')).toBeUndefined();
  });

  it('a lost conversation offers nothing', () => {
    act(() => feeds[feeds.length - 1]!.onClosed(0));
    expect(button('Red')).toBeUndefined();
  });
});
