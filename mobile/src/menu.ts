export type MenuChoice = { key: string; label: string };

const CHOICE = /^\s*(❯\s*)?(\d)\.\s+(.+?)\s*$/;
const BOTTOM_ROWS = 8;

/** Reads a selection menu (Claude Code's) off the bottom of the screen, or null.
 *  A menu is the last block of 2+ consecutive numbered lines with exactly one `❯` cursor,
 *  keys 1..n in order, ending within the bottom 8 non-empty rows. Numbered prose has no cursor. */
export function parseMenu(lines: string[]): MenuChoice[] | null {
  return findMenu(lines)?.choices ?? null;
}

/** The menu `parseMenu` reads, with the index of its first choice's line. */
function findMenu(lines: string[]): { choices: MenuChoice[]; start: number } | null {
  const choices: (MenuChoice & { cursor: boolean })[] = [];
  let last = -1; // index of the last line of the block (choice or wrapped continuation)
  let block: typeof choices = [];
  let blockStart = -1;
  let blockEnd = -1;
  for (let i = 0; i < lines.length; i++) {
    const m = CHOICE.exec(lines[i]!);
    if (m) {
      if (last !== i - 1) block = [];
      if (block.length === 0) blockStart = i;
      block.push({ key: m[2]!, label: m[3]!, cursor: !!m[1] });
      last = i;
      blockEnd = i;
    } else if (block.length > 0 && last === i - 1 && /^\s+\S/.test(lines[i]!)) {
      // A label wrapped onto an indented, unnumbered line.
      const tail = block[block.length - 1]!;
      tail.label += ` ${lines[i]!.trim()}`;
      last = i;
      blockEnd = i;
    }
  }
  choices.push(...block);
  if (choices.length < 2) return null;
  if (choices.filter((c) => c.cursor).length !== 1) return null;
  if (!choices.every((c, i) => c.key === String(i + 1))) return null;
  let below = 0;
  for (let i = blockEnd; i < lines.length; i++) if (lines[i]!.trim()) below++;
  if (below > BOTTOM_ROWS) return null;
  return { choices: choices.map(({ key, label }) => ({ key, label })), start: blockStart };
}

const MIN_RULE = 20; // columns; a shorter line of dashes is never the width of a screen
// Both from the first column: what is drawn inside a block (a command, a table) is indented.
const EDGE = /^─+$/;
const INNER_RULE = /^[╌╍┄┅┈┉]+$/;
const NO_WIDTH = /[\u0300-\u036f\u200b-\u200f\u20d0-\u20ff\ufe00-\ufe0f]/g; // combining marks, joiners, variation selectors

const columns = (row: string): number => [...row.trimEnd().replace(NO_WIDTH, '')].length;

/** What the menu on the screen asks: all the lines of its own block above the first choice, without
 * the dashed rules, the shared indentation and repeated blank lines. It comes whole or not at all: null
 * when there is no menu or its block is not understood, as a wrong or partial question above an
 * approval button is worse than none.
 *  It reads the layout only, never the words. The block starts under the nearest `─` rule as wide as
 * the screen, its dashed rules come in pairs, and all of its text is indented: anything else in the
 * first column is the conversation's, or a drawing not understood.
 *  `wrapped`: the rows that carry on the row above because the terminal broke the line (a screen made
 * narrower, before the agent draws it again). Such a row of text stays, as a row of its own, but never
 * passes for a rule: it can be the rest of a line drawn inside the command. */
export function menuQuestion(lines: string[], wrapped: readonly number[] = []): string | null {
  const menu = findMenu(lines);
  if (!menu) return null;
  const carriesOn = new Set(wrapped);
  if (carriesOn.has(menu.start)) return null;
  // The screen's width is not told; nothing on it is wider than a rule across it.
  const width = Math.max(MIN_RULE, ...lines.map(columns));
  /** A rule the agent drew across the screen, in one row. */
  const isRule = (row: number, rule: RegExp): boolean => {
    const line = lines[row]!.trimEnd();
    if (!rule.test(line) || line.length !== width || carriesOn.has(row) || carriesOn.has(row + 1)) return false;
    // The marks can be lost (line feeds over old rows): a row above that runs into this one is its start.
    const above = (lines[row - 1] ?? '').trimEnd();
    return !(above.endsWith(line[0]!) && columns(above) === width);
  };
  const block: { text: string; wrapped: boolean }[] = [];
  let dashed = 0;
  let top = menu.start - 1;
  for (; top >= 0; top--) {
    const text = lines[top]!.trimEnd();
    if (isRule(top, EDGE)) break;
    if (isRule(top, INNER_RULE)) {
      dashed++;
      block.unshift({ text: '', wrapped: false });
      continue;
    }
    const rest = carriesOn.has(top);
    if (/^\S/.test(text) && (!rest || INNER_RULE.test(text) || (EDGE.test(text) && text.length === width))) return null;
    block.unshift({ text, wrapped: rest });
  }
  if (top < 0) return null; // the block's top is not on the screen
  if (dashed % 2) return null; // the solid rule stands inside the dashed ones: not the block's top
  const shown = block.filter((l, i) => l.text || block[i - 1]?.text); // one blank line of several, none at the start
  if (shown.length > 0 && !shown[shown.length - 1]!.text) shown.pop();
  if (shown.length === 0) return null;
  const indent = Math.min(...shown.filter((l) => l.text && !l.wrapped).map((l) => l.text.search(/\S/)));
  return shown.map((l) => (l.wrapped ? l.text : l.text.slice(indent))).join('\n');
}
