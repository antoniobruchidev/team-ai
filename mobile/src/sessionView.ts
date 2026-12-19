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

/** Whether the list goes on showing the newest entry. Only the owner's own scrolling changes that: the
 * list also moves by itself, to keep its place when an entry is added. */
export const following = (a: { was: boolean; byHand: boolean; offset: number }): boolean =>
  a.byHand ? a.offset <= AWAY : a.was;

/** `maintainVisibleContentPosition` for the list. React Native compares the threshold with the scroll
 * place in points on iPhone, but in pixels on Android. */
export const keepPlace = (os: string, pixelRatio: number) => ({
  minIndexForVisible: 0,
  autoscrollToTopThreshold: Math.round(AWAY * (os === 'android' ? pixelRatio : 1)),
});

/** The room the arrow under a scrolled area takes. */
export const ARROW = 18;

/** The area's content needs scrolling. */
export const overflows = (s: Scrolled): boolean => s.content > s.viewport + 4;

/** The least height of a scrolled area with its arrow, so that `visible` points of it (or all of it) show. */
export const leastHeight = (s: Scrolled, visible: number): number => Math.min(s.content, visible) + (overflows(s) ? ARROW : 0);
