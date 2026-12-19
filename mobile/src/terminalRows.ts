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

type Screen = ReturnType<typeof liveScreen>;

/** Tells the screen when it changed, at most once every `everyMs`, and once after each `reset` even if it
 * did not: the app forgets what it read whenever the feed comes up again. */
export function createScreens(read: () => Screen, post: (screen: Screen & { turn: number }) => void, everyMs: number) {
  let shown: string | null = null;
  let turn = 0;
  let timer: ReturnType<typeof setTimeout> | null = null;
  const changed = () => {
    if (timer !== null) return;
    timer = setTimeout(() => {
      timer = null;
      const { lines, wrapped } = read();
      const text = `${wrapped.join()}\n${lines.join('\n')}`;
      if (text === shown) return;
      shown = text;
      post({ turn, lines, wrapped });
    }, everyMs);
  };
  return {
    changed,
    reset(next: number): void {
      turn = next;
      shown = null;
      changed();
    },
  };
}

/** Clears the terminal once the output written before is drawn: xterm draws it later, and a bare reset
 * would come first. `done` runs right after it, before any output written later. */
export function resetInOrder(term: Pick<Terminal, 'write' | 'reset'>, done: () => void): void {
  term.write('', () => {
    term.reset();
    done();
  });
}
