import type { Readiness } from './conversation';

export type Layer = 'conversation' | 'terminal';

/** How long a pane waits for a conversation before it shows the terminal: a start-up prompt may be
 * waiting there, and an older TeamAI is recognised only after several tries. */
export const NOT_YET_MS = 3000;

/** Which layer a pane shows, whether it says that the conversation can't be shown, and whether the owner
 * can switch. `late` is true once a conversation not there yet was waited for NOT_YET_MS. */
export function layerOf(a: { view: Layer; readiness: Readiness; late: boolean }): {
  layer: Layer;
  unavailable: boolean;
  canSwitch: boolean;
} {
  if (a.readiness === 'broken') return { layer: 'terminal', unavailable: true, canSwitch: false };
  if (a.readiness !== 'ready' && a.late) return { layer: 'terminal', unavailable: false, canSwitch: false };
  return { layer: a.view, unavailable: false, canSwitch: true };
}

/** Sizes of a scrolled area, in points; `offset` is how far it is from its start. */
export interface Scrolled {
  offset: number;
  viewport: number;
  content: number;
}

/** In the conversation's list, which starts at the newest entry: less than a screen is left above. */
export const nearTop = (s: Scrolled): boolean =>
  s.viewport > 0 && s.content > 0 && s.content - s.viewport - s.offset < s.viewport;

/** There is more under what shows; sizes are rounded, so a few points don't count. */
export const moreBelow = (s: Scrolled): boolean => s.viewport > 0 && s.content - s.viewport - s.offset > 4;

/** When the screen was last seen to change, for `stateLine`: while the terminal's feed was down nobody
 * looked, so stillness counts from its return. 0 while no screen was seen. */
export const stillSince = (changedAt: number, upSince: number): number => (changedAt === 0 ? 0 : Math.max(changedAt, upSince));

/** Further than this from the newest entry the owner is reading, and the list stays where it is. */
const AWAY = 60;

/** After the content grew, the list's own moves are told within this, in any order. */
const OWN_MOVE_MS = 250;
/** A scroll that is the first to tell the new height is taken for the list's own for this long. */
const LATE_MOVE_MS = 2000;

/** Whether the list goes on showing the newest entry, and what is needed to judge the next event. */
export interface Following {
  on: boolean;
  /** The last event asks for a scroll to the newest entry. */
  toLatest: boolean;
  /** The content's height in the last scroll event, and as last told by the content itself. */
  scrolledHeight: number;
  contentHeight: number;
  /** When the content last grew, or the list was sent to the newest entry. */
  grownAt: number;
}

export const followStart: Following = { on: true, toLatest: false, scrolledHeight: 0, contentHeight: 0, grownAt: -Infinity };

/** `at` is in ms. `byHand`: a finger is on the list, or it still rolls from one. The ends of a drag and of
 * its rolling are scroll events too: they tell the true place, while the last one before may be lost. */
export type ListEvent =
  | { type: 'scroll'; offset: number; height: number; byHand: boolean; at: number }
  | { type: 'content'; height: number; viewport: number; byHand: boolean; at: number }
  | { type: 'latest'; at: number };

/** Only the owner's scrolling ends following, with a finger or without (a screen reader sends no drag),
 * and only growth, or the move it causes, sends the list back to the newest entry. When the content
 * grows, the list also moves by itself to keep its place. Nothing marks that scroll, and it can be told
 * before the new height, after it, or never. So a scroll is the list's own when the growth was just now,
 * or when it is the first to tell a height that the content has not told yet, or told a moment ago. */
export function followAfter(f: Following, e: ListEvent): Following {
  if (e.type === 'latest') return { ...f, on: true, toLatest: true, grownAt: e.at };
  if (e.type === 'content') {
    const grew = e.height > f.contentHeight;
    const on = f.on || e.height <= e.viewport; // a list that fits on the screen sends no scroll event
    return { ...f, on, toLatest: grew && on && !e.byHand, contentHeight: e.height, grownAt: grew ? e.at : f.grownAt };
  }
  const first = Math.abs(e.height - f.scrolledHeight) > 1;
  const grown = first && (e.height > f.contentHeight + 1 || e.at < f.grownAt + LATE_MOVE_MS);
  const own = !e.byHand && (grown || e.at < f.grownAt + OWN_MOVE_MS);
  const on = e.offset <= 1 || (own ? f.on : e.offset <= AWAY);
  // The growth moved the list, maybe after it was sent back (Android): send it again. Once for a height.
  const toLatest = own && grown && f.on && e.offset > 1;
  return { ...f, on, toLatest, scrolledHeight: e.height, grownAt: grown ? e.at : f.grownAt };
}

/** The room the arrow under a scrolled area takes. */
export const ARROW = 18;

/** The area's content needs scrolling. */
export const overflows = (s: Scrolled): boolean => s.content > s.viewport + 4;

/** The least height of a scrolled area with its arrow, so that `visible` points of it (or all of it) show. */
export const leastHeight = (s: Scrolled, visible: number): number => Math.min(s.content, visible) + (overflows(s) ? ARROW : 0);
