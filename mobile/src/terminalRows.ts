// What the terminal page tells the app about its screen. Pure: bundled into the page, and tested with xterm itself.
import type { Terminal } from '@xterm/xterm';

/** The live screen, top to bottom, whatever the user has scrolled to; trailing spaces trimmed.
 * `wrapped`: the rows that carry on the row above them, because the terminal (not the agent) broke the line. */
export function liveScreen(term: Pick<Terminal, 'buffer' | 'rows'>): { lines: string[]; wrapped: number[] } {
  const buf = term.buffer.active;
  const lines: string[] = [];
  const wrapped: number[] = [];
  for (let row = 0; row < term.rows; row++) {
    const line = buf.getLine(buf.baseY + row);
    lines.push(line?.translateToString(true) ?? '');
    if (line?.isWrapped) wrapped.push(row);
  }
  return { lines, wrapped };
}
