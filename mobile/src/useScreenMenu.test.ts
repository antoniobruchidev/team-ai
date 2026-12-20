import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { useScreenMenu } from './useScreenMenu';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

type Input = Parameters<typeof useScreenMenu>[0];
let got: ReturnType<typeof useScreenMenu>;
let renderer: ReactTestRenderer;
const Probe = (a: Input) => {
  got = useScreenMenu(a);
  return null;
};
const render = (over: Partial<Input> = {}) => createElement(Probe, { hasMenus: true, running: true, unreachable: false, ...over });
const screen = (...lines: string[]) => act(() => got.onScreen(lines));
const ask = (question: string) => ['─'.repeat(40), ` ${question}`, ' ❯ 1. Yes', '   2. No'];
/** The terminal's feed goes down and comes up again. */
const flap = () => {
  act(() => got.onUp(false));
  act(() => got.onUp(true));
};

beforeEach(() => {
  jest.useFakeTimers({ now: 1_000_000 });
  act(() => {
    renderer = create(render());
  });
  act(() => got.onUp(true));
});
afterEach(() => {
  act(() => renderer.unmount());
  jest.useRealTimers();
});

it('changedAt moves only when the text on the screen changed', () => {
  expect(got.changedAt).toBe(0);
  screen('one', '');
  expect(got.changedAt).toBe(1_000_000);
  jest.setSystemTime(1_005_000);
  screen('one', '');
  expect(got.changedAt).toBe(1_000_000);
  screen('two', '');
  expect(got.changedAt).toBe(1_005_000);
});

it('a terminal opened afresh on the same text is no change', () => {
  screen('one');
  jest.setSystemTime(1_005_000);
  flap();
  screen('', '');
  screen('one');
  expect(got.changedAt).toBe(1_000_000);
});

it('an agent that stopped takes its screen with it', () => {
  screen('one');
  act(() => renderer.update(render({ running: false })));
  act(() => renderer.update(render()));
  expect(got.changedAt).toBe(0);
  jest.setSystemTime(1_005_000);
  screen('one');
  expect(got.changedAt).toBe(1_005_000);
});

it('gives the question with its menu, also when only the question differs', () => {
  expect(got.question).toBeNull();
  screen(...ask('First?'));
  expect(got).toMatchObject({ question: 'First?', offered: [{ key: '1' }, { key: '2' }] });
  screen(...ask('Second?'));
  expect(got.question).toBe('Second?');
  screen('done');
  expect(got).toMatchObject({ question: null, offered: null });
});

it('a menu whose question is not understood is offered with a null question', () => {
  screen('● text', ' ❯ 1. Yes', '   2. No');
  expect(got.offered).toHaveLength(2);
  expect(got.question).toBeNull();
});

it('gives no question while its menu is hidden', () => {
  screen(...ask('First?'));
  act(() => got.answer(got.offered));
  expect(got).toMatchObject({ question: null, offered: null });
});

it('reads the question with the rows the terminal wrapped', () => {
  const lines = ['─'.repeat(40), ` ${'x'.repeat(39)}`, 'yy', ' ❯ 1. Yes', '   2. No'];
  act(() => got.onScreen(lines, [2]));
  expect(got.question).toBe(`${'x'.repeat(39)}\nyy`);
  act(() => got.onScreen(lines)); // an older page does not tell: text in the first column
  expect(got.question).toBeNull();
});

describe('a menu is offered only from a screen read since the feed came up', () => {
  it('none while the feed is down, also when a late screen of before arrives', () => {
    screen(...ask('First?'));
    act(() => got.onUp(false));
    expect(got).toMatchObject({ offered: null, question: null });
    screen(...ask('First?'));
    expect(got.offered).toBeNull();
  });
  it('none after it came up until a screen was read; then the same menu again', () => {
    screen(...ask('First?'));
    flap();
    expect(got.offered).toBeNull();
    screen(...ask('First?'));
    expect(got).toMatchObject({ question: 'First?', offered: [{ key: '1' }, { key: '2' }] });
  });
  it('then another menu, or none', () => {
    screen(...ask('First?'));
    flap();
    screen(...ask('Second?'));
    expect(got.question).toBe('Second?');
    flap();
    screen('done');
    expect(got.offered).toBeNull();
  });
});
