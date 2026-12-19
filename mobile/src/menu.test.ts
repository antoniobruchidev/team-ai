import { menuQuestion, parseMenu } from './menu';

const permission = [
  '● Bash(scripts/test-web.sh)',
  '',
  'Do you want to run scripts/test-web.sh?',
  '❯ 1. Yes',
  "  2. Yes, and don't ask again",
  '  3. No, and tell Claude what to do differently',
  '',
  'Esc to cancel',
];

describe('parseMenu', () => {
  it('test_parses_permission_menu', () => {
    expect(parseMenu(permission)).toEqual([
      { key: '1', label: 'Yes' },
      { key: '2', label: "Yes, and don't ask again" },
      { key: '3', label: 'No, and tell Claude what to do differently' },
    ]);
  });

  it('parses with Esc to cancel directly under the menu and blank padding rows', () => {
    const lines = [...permission.slice(0, 6), 'Esc to cancel', '', '', ''];
    expect(parseMenu(lines)?.map((c) => c.key)).toEqual(['1', '2', '3']);
  });

  it('test_ignores_numbered_prose_without_cursor', () => {
    expect(parseMenu(['Plan:', '1. Install', '2. Build', '3. Ship', '', '> '])).toBeNull();
  });

  it('ignores a single numbered line, a cursor on a one-line block, and keys out of order', () => {
    expect(parseMenu(['❯ 1. Only'])).toBeNull();
    expect(parseMenu(['❯ 2. A', '  3. B'])).toBeNull();
    expect(parseMenu(['❯ 1. A', '  3. B'])).toBeNull();
  });

  it('needs exactly one cursor', () => {
    expect(parseMenu(['❯ 1. A', '❯ 2. B'])).toBeNull();
  });

  it('test_ignores_menu_scrolled_far_up', () => {
    const below = Array.from({ length: 9 }, (_, i) => `output line ${i}`);
    expect(parseMenu([...permission.slice(2, 6), ...below])).toBeNull();
  });

  it('accepts a menu whose last line is the 8th non-empty row from the bottom', () => {
    const below = Array.from({ length: 7 }, (_, i) => `output line ${i}`);
    expect(parseMenu([...permission.slice(2, 6), '', ...below])).not.toBeNull();
  });

  it('test_joins_wrapped_label', () => {
    const lines = [
      'Do you want to proceed?',
      '❯ 1. Yes',
      "  2. Yes, and don't ask again for",
      '     scripts/test-web.sh commands',
      '  3. No, and tell Claude what to do',
      '     differently',
      'Esc to cancel',
    ];
    expect(parseMenu(lines)).toEqual([
      { key: '1', label: 'Yes' },
      { key: '2', label: "Yes, and don't ask again for scripts/test-web.sh commands" },
      { key: '3', label: 'No, and tell Claude what to do differently' },
    ]);
  });

  it('uses the last block when an older menu is above it', () => {
    const lines = ['❯ 1. Old', '  2. Older', 'result', '❯ 1. New', '  2. Newer'];
    expect(parseMenu(lines)).toEqual([
      { key: '1', label: 'New' },
      { key: '2', label: 'Newer' },
    ]);
  });
});

/** The recorded screens of Claude Code 2.1.353 (docs/superpowers/spikes/2026-12-19-transcripts.md), made-up text. */
const rule = (n: number, ch = '─') => ch.repeat(n);
const permissionScreen = (cols: number, command = [' echo first > first.txt']) => [
  '❯ Write a file for me',
  '',
  '● Bash(echo first > first.txt)',
  '  ⎿  Waiting…',
  '',
  rule(cols),
  ' Bash command',
  ' Write "first" into first.txt',
  '',
  rule(cols, '╌'),
  ...command,
  rule(cols, '╌'),
  '',
  ' Do you want to proceed?',
  ' ❯ 1. Yes',
  '   2. Yes, and always allow access to',
  '      /home/user/project from this project',
  '   3. No',
  '',
  ' tab to amend · esc to cancel',
];
const questionScreen = (question: string[]) => [
  '❯ Ask me which fruit I like.',
  '',
  rule(110),
  '  Ask · Fruit',
  '',
  ...question,
  '  ❯ 1. Apple',
  '       The apple.',
  '    2. Pear',
  '       The pear.',
  '',
  '  ↑/↓ to navigate · enter to select · esc to cancel',
];
const choices = [' ❯ 1. Ja', '   2. Nein'];

describe('menuQuestion', () => {
  it.each([110, 48])('gives the command and its question, at %d columns', (cols) => {
    expect(parseMenu(permissionScreen(cols))).toHaveLength(3);
    expect(menuQuestion(permissionScreen(cols))).toBe(
      'Bash command\nWrite "first" into first.txt\n\necho first > first.txt\n\nDo you want to proceed?',
    );
  });

  it('gives a question of several lines, without its choices', () => {
    expect(menuQuestion(questionScreen(['  Which fruit do you like:', '  apple or pear?']))).toBe(
      'Ask · Fruit\n\nWhich fruit do you like:\napple or pear?',
    );
  });

  it('reads the layout, not the words, and keeps the indentation inside the block', () => {
    expect(menuQuestion([rule(40), ' Skript', '   if x:', '     y()', ' Weiter?', ...choices])).toBe('Skript\n  if x:\n    y()\nWeiter?');
  });

  it('is null at any other full-width line or box edge: only a ─ rule ends the block', () => {
    for (const edge of [`╭${rule(38)}╮`, `╰${rule(38)}╯`, rule(40, '▔'), rule(40, '━'), rule(40, '═')]) {
      expect(menuQuestion([rule(40), ' outside', edge, ' Weiter?', ...choices])).toBeNull();
    }
  });

  it('never gives a part of a block with a box in it', () => {
    const box = [`╭${rule(38)}╮`, `│ rm -r build${' '.repeat(26)}│`, `╰${rule(38)}╯`];
    const around = (b: string[]) => [rule(40), ' Bash command', ...b, ' Do you want to proceed?', ...choices];
    expect(menuQuestion(around(box))).toBeNull();
    const indented = [` ╭${rule(37)}╮`, ` │ rm -r build${' '.repeat(25)}│`, ` ╰${rule(37)}╯`];
    expect(menuQuestion(around(indented))).toBe(['Bash command', ...indented.map((l) => l.slice(1)), 'Do you want to proceed?'].join('\n'));
  });

  it('is null when a solid rule stands between the two dashed ones', () => {
    expect(menuQuestion(permissionScreen(60, [' rm -r build', rule(60), ' echo ok']))).toBeNull();
  });

  it('marks that take no column do not make a line wider than the rule', () => {
    const line = ` ${'e\u0301'.repeat(30)}`;
    expect(menuQuestion([rule(40), line, ...choices])).toBe(line.trim());
  });

  it('is null with nothing above the menu, or only blank lines', () => {
    expect(menuQuestion(choices)).toBeNull();
    expect(menuQuestion(['', '', ...choices])).toBeNull();
    expect(menuQuestion([' outside', rule(40), '', ...choices])).toBeNull();
    expect(menuQuestion([rule(40), rule(40, '╌'), ...choices])).toBeNull();
  });

  it('is null when the top of the block is not on the screen', () => {
    expect(menuQuestion(permissionScreen(110).slice(6))).toBeNull();
    expect(menuQuestion(permission)).toBeNull();
  });

  it('is null when conversation text stands between the rule and the menu', () => {
    expect(menuQuestion([rule(40), '● Done with that.', '', ' Weiter?', ...choices])).toBeNull();
  });

  it('is null when there is no menu', () => {
    expect(menuQuestion([rule(40), ' Plan:', ' 1. Install', ' 2. Build'])).toBeNull();
    expect(menuQuestion([])).toBeNull();
  });

  it('gives a long command whole, with the lines and the menu drawn inside it', () => {
    const command = [
      ' rm -r build && cp -r a/very/long/path/to/some/folder another',
      ' /long/path',
      ` ${rule(59)}`,
      ' ┌───┐',
      ' ❯ 1. Yes',
      '   2. No',
      ' echo ok',
    ];
    expect(menuQuestion(permissionScreen(62, command))).toBe(
      [
        'Bash command',
        'Write "first" into first.txt',
        '',
        'rm -r build && cp -r a/very/long/path/to/some/folder another',
        '/long/path',
        rule(59),
        '┌───┐',
        '❯ 1. Yes',
        '  2. No',
        'echo ok',
        '',
        'Do you want to proceed?',
      ].join('\n'),
    );
  });

  it('does not take a short line for a full-width rule', () => {
    expect(menuQuestion([' a line that is much wider than the rule below it', rule(30), ' Weiter?', ...choices])).toBeNull();
    expect(menuQuestion(['───', ' Weiter?', ...choices])).toBeNull();
  });

  it('gives a long block whole', () => {
    const body = Array.from({ length: 30 }, (_, i) => `line ${i + 1}`);
    expect(menuQuestion([rule(40), ...body.map((l) => ` ${l}`), ...choices])).toBe(body.join('\n'));
  });

  describe('rows the terminal wrapped', () => {
    const head = [rule(40), ' rm -r /data'];
    const tail = [' echo ok', ' Weiter?', ...choices];

    it('is null when the rule that would end the block is a wrapped row, or goes on in the next', () => {
      expect(menuQuestion([...head, ` ${rule(39)}`, rule(40), ...tail], [3])).toBeNull();
      expect(menuQuestion([rule(40), '  x', ' Weiter?', ...choices], [1])).toBeNull();
    });

    it('is null when the row above runs into the rule, also when nothing says it is wrapped', () => {
      expect(menuQuestion([...head, ` ${rule(39)}`, rule(40), ...tail])).toBeNull();
    });

    it('keeps wrapped text in the first column as a row of its own', () => {
      expect(menuQuestion([...head, ` ${'x'.repeat(39)}`, 'yy', ...tail], [3])).toBe(`rm -r /data\n${'x'.repeat(39)}\nyy\necho ok\nWeiter?`);
    });

    it('is null when the first choice is itself the rest of a line', () => {
      expect(menuQuestion([...head, ` ${'x'.repeat(39)}`, ...choices], [3])).toBeNull();
    });
  });

  it('takes a dashed line in the first column for a rule only at full width and unwrapped', () => {
    const around = (b: string[], wrapped?: number[]) => menuQuestion([rule(40), ' rm', ...b, ' ls', ...b, ' Weiter?', ...choices], wrapped);
    expect(around([rule(40, '╌')])).toBe('rm\n\nls\n\nWeiter?');
    expect(around([rule(39, '╌')])).toBeNull();
    expect(around([rule(40, '╌')], [2, 4])).toBeNull();
    expect(around([rule(40, '╌'), rule(5, '╌')], [3, 6])).toBeNull();
  });
});
