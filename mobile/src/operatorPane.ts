import type { MenuChoice } from './menu';

export type PaneState = 'pick' | 'loading' | 'stopped' | 'running';

/** What the Operator pane shows. `error` is shown under Start operator by the screen. */
export function paneState(a: { slug: string | null; loaded: boolean; running: boolean; error: string | null }): PaneState {
  if (!a.slug) return 'pick';
  if (!a.loaded) return 'loading';
  return a.running ? 'running' : 'stopped';
}

const sig = (m: MenuChoice[] | null) => (m ? JSON.stringify(m) : '');

/** The menu to offer, or null. A menu already answered stays hidden until the screen shows a
 *  different one (the screen ticks several times a second, so a slow redraw cannot be tapped twice). */
export function shownMenu(a: {
  menu: MenuChoice[] | null;
  hasMenus: boolean;
  running: boolean;
  answered: MenuChoice[] | null;
}): MenuChoice[] | null {
  if (!a.menu || !a.hasMenus || !a.running) return null;
  if (a.answered && sig(a.answered) === sig(a.menu)) return null;
  return a.menu;
}
