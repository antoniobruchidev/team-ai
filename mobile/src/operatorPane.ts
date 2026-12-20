import type { MenuChoice } from './menu';

export type PaneState = 'pick' | 'loading' | 'stopped' | 'running';

/** What the Operator pane shows. `error` is shown under Start operator by the screen. */
export function paneState(a: { slug: string | null; loaded: boolean; running: boolean; error: string | null }): PaneState {
  if (!a.slug) return 'pick';
  if (!a.loaded) return 'loading';
  return a.running ? 'running' : 'stopped';
}

/** A menu's content as one string: the same question asked twice has the same signature. */
export const menuSig = (m: MenuChoice[] | null): string => (m ? JSON.stringify(m) : '');

export const sameMenu = (a: MenuChoice[] | null, b: MenuChoice[] | null): boolean => menuSig(a) === menuSig(b);

/** What the buttons are keyed by: the same choices under another question are another menu, and its
 * buttons settle anew. */
export const choicesKey = (m: MenuChoice[], question: string | null): string => JSON.stringify([m, question]);

/** How long a menu's buttons stay disabled after it appears or changes: a tap meant for the last one
 * cannot land on it. */
export const MENU_SETTLE_MS = 400;

/** The menu to offer, or null. A menu already answered stays hidden until the screen shows a
 *  different one (the screen ticks several times a second, so a slow redraw cannot be tapped twice).
 *  None while TeamAI cannot be reached: the screen may be frozen, and a tap would answer whatever menu
 *  is live now. */
export function shownMenu(a: {
  menu: MenuChoice[] | null;
  hasMenus: boolean;
  running: boolean;
  answered: MenuChoice[] | null;
  unreachable: boolean;
}): MenuChoice[] | null {
  if (!a.menu || !a.hasMenus || !a.running || a.unreachable) return null;
  if (a.answered && sameMenu(a.answered, a.menu)) return null;
  return a.menu;
}

/** TeamAI can be reached again: a terminal that may have been frozen meanwhile is opened afresh. */
export const reconnected = (wasUnreachable: boolean, unreachable: boolean): boolean => wasUnreachable && !unreachable;

/** Whose menu a choice button answers. */
export type MenuTarget = { kind: 'operator'; slug: string } | { kind: 'super' };

/** Where the owner's text is posted. Typing into Super needs the unlock. */
export function textRequest(target: MenuTarget): { path: string; unlock: boolean } {
  return target.kind === 'super'
    ? { path: '/api/super/text', unlock: true }
    : { path: `/api/workflows/${encodeURIComponent(target.slug)}/operator/text`, unlock: false };
}

/** Where a menu key is posted. Super's terminal is watched unlocked, so its key carries the unlock. */
export function keyRequest(target: MenuTarget): { path: string; unlock: boolean } {
  return target.kind === 'super'
    ? { path: '/api/super/key', unlock: true }
    : { path: `/api/workflows/${encodeURIComponent(target.slug)}/operator/key`, unlock: false };
}
