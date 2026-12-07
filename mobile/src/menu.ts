export type MenuChoice = { key: string; label: string };

const CHOICE = /^\s*(❯\s*)?(\d)\.\s+(.+?)\s*$/;
const BOTTOM_ROWS = 8;

/** Reads a selection menu (Claude Code's) off the bottom of the screen, or null.
 *  A menu is the last block of 2+ consecutive numbered lines with exactly one `❯` cursor,
 *  keys 1..n in order, ending within the bottom 8 non-empty rows. Numbered prose has no cursor. */
export function parseMenu(lines: string[]): MenuChoice[] | null {
  const choices: (MenuChoice & { cursor: boolean })[] = [];
  let last = -1; // index of the last line of the block (choice or wrapped continuation)
  let block: typeof choices = [];
  let blockEnd = -1;
  for (let i = 0; i < lines.length; i++) {
    const m = CHOICE.exec(lines[i]!);
    if (m) {
      if (last !== i - 1) block = [];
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
  return choices.map(({ key, label }) => ({ key, label }));
}
