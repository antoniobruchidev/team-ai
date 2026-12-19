/** A busy agent whose screen has not changed for this long may be waiting for the owner. */
export const STILL_MS = 10_000;

/** The line a pane shows about its agent, or null for none. `waiting` is what TeamAI says (only Claude
 * Code tells it), `menu` a menu on the screen. `changedAt` is the screen's last change, 0 before the
 * first: only a screen that was seen can be still. */
export function stateLine(a: {
  state: string;
  waiting: boolean;
  menu: boolean;
  changedAt: number;
  now: number;
}): 'Working…' | 'Waiting for you' | 'May be waiting for you' | null {
  if (a.state === 'stopped' || a.state === 'disconnected') return null;
  if (a.waiting || a.menu) return 'Waiting for you';
  if (a.state !== 'busy' && a.state !== 'starting') return null;
  return a.changedAt > 0 && a.now - a.changedAt >= STILL_MS ? 'May be waiting for you' : 'Working…';
}
