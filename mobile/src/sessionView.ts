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
