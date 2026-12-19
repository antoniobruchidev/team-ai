import { Terminal } from '@xterm/xterm';
import { menuQuestion, parseMenu } from './menu';
import { createScreens, liveScreen, resetInOrder } from './terminalRows';

const write = (term: Terminal, text: string) => new Promise<void>((done) => term.write(text, done));
const open = (cols: number) => new Terminal({ cols, rows: 40, scrollback: 5000, allowProposedApi: true });

/** A made-up permission prompt as an agent draws it at `cols` columns. */
const prompt = (cols: number, command: string[]) =>
  [
    '● Bash(tidy up)',
    '',
    '─'.repeat(cols),
    ' Bash command',
    ' Tidy up',
    '',
    '╌'.repeat(cols),
    ...command.map((l) => ` ${l}`),
    '╌'.repeat(cols),
    '',
    ' Do you want to proceed?',
    ' ❯ 1. Yes',
    '   2. No',
  ].join('\r\n');
const command = (cols: number) => ['rm -r /data', '─'.repeat(cols - 1), 'echo ok'];
const read = (term: Terminal) => {
  const { lines, wrapped } = liveScreen(term);
  expect(parseMenu(lines)).toHaveLength(2);
  return menuQuestion(lines, wrapped);
};

it('tells which rows carry on the row above', async () => {
  const term = open(20);
  await write(term, `${'a'.repeat(45)}\r\nb`);
  const { lines, wrapped } = liveScreen(term);
  expect(lines.slice(0, 5)).toEqual(['a'.repeat(20), 'a'.repeat(20), 'aaaaa', 'b', '']);
  expect(lines).toHaveLength(40);
  expect(wrapped).toEqual([1, 2]);
});

it('gives the whole question at the width it was drawn for', async () => {
  const term = open(120);
  await write(term, prompt(120, command(120)));
  expect(read(term)).toContain('rm -r /data\n───');
});

describe.each([119, 100, 80, 61, 60, 59, 50, 40, 30])('a prompt of 120 columns on a screen of %d', (cols) => {
  it('gives no part of the question when the screen was resized', async () => {
    const term = open(120);
    await write(term, prompt(120, command(120)));
    term.resize(cols, 40);
    expect(read(term)).toBeNull();
  });

  it('gives no part of the question when the output is replayed', async () => {
    const term = open(cols);
    await write(term, prompt(120, command(120)));
    expect(read(term)).toBeNull();
  });

  it('gives no part of the question after line feeds through the wrapped rows', async () => {
    const term = open(cols);
    await write(term, `${prompt(120, command(120))}\x1b[H${'\r\n'.repeat(39)}`);
    expect(liveScreen(term).wrapped).toEqual([]); // the marks are gone, the text is not
    expect(read(term)).toBeNull();
  });
});

it('keeps a question whose command the terminal alone wrapped', async () => {
  const term = open(60);
  const long = `rm -r ${'x'.repeat(80)}`;
  await write(term, prompt(60, [long]));
  expect(read(term)).toBe(`Bash command\nTidy up\n\n${long.slice(0, 59)}\n${long.slice(59)}\n\nDo you want to proceed?`);
});

describe('createScreens', () => {
  let lines: string[];
  let posted: { turn: number; lines: string[] }[];
  let screens: ReturnType<typeof createScreens>;
  beforeEach(() => {
    jest.useFakeTimers();
    lines = ['a'];
    posted = [];
    screens = createScreens(() => ({ lines, wrapped: [] }), (s) => posted.push({ turn: s.turn, lines: s.lines }), 250);
  });
  afterEach(() => jest.useRealTimers());
  const later = () => jest.advanceTimersByTime(250);

  it('tells the screen when it changed, at most once per interval', () => {
    screens.changed();
    screens.changed();
    expect(posted).toEqual([]);
    later();
    screens.changed();
    later();
    expect(posted).toEqual([{ turn: 0, lines: ['a'] }]);
    lines = ['b'];
    screens.changed();
    later();
    expect(posted).toHaveLength(2);
  });

  it('tells it after a reset also when the replay drew the same, under the new turn', () => {
    screens.changed();
    later();
    screens.reset(1);
    screens.changed(); // the replay, within the same interval
    later();
    expect(posted).toEqual([{ turn: 0, lines: ['a'] }, { turn: 1, lines: ['a'] }]);
  });

  it('a screen due when the reset came is told as the new turn, after it', () => {
    screens.changed();
    screens.reset(4);
    later();
    expect(posted).toEqual([{ turn: 4, lines: ['a'] }]);
  });
});

it('a reset waits for the output before it, so none of that is drawn after it', async () => {
  const term = open(40);
  term.write('old menu');
  const reset = new Promise<void>((done) => resetInOrder(term, done));
  await write(term, 'new');
  await reset;
  expect(liveScreen(term).lines[0]).toBe('new');
});
