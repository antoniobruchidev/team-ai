/**
 * The #48 hand measurements, shared by the camera hook and the body tracker (moves/bodyTracker).
 * Pure: no DOM, React or MediaPipe.
 */

/** One hand as the tracker reports it: 21 landmarks in normalized image coordinates (unmirrored). */
export interface TrackerHand {
  /** `z` is depth relative to the wrist, roughly in units of the image width (absent in old fakes). */
  landmarks: { x: number; y: number; z?: number }[]
  /** The owner's hand (not the image side), when the tracker can tell. */
  side?: 'left' | 'right'
}

/** A hand in a tracked frame: id by spatial continuity, mirrored, 0..1 of the usable camera area. */
export interface TrackedHand {
  id: string
  x: number
  y: number
  /** Thumb-tip to index-tip distance over palm size. */
  pinch: number
}

export interface TrackedFrame {
  t: number
  hands: TrackedHand[]
}

/** The outer fraction of the camera image on each side that maps outside the canvas. */
export const CAMERA_MARGIN = 0.1

// Landmark indices (MediaPipe hand model).
const WRIST = 0
const THUMB_TIP = 4
const INDEX_TIP = 8
const MIDDLE_MCP = 9

const clamp01 = (v: number) => Math.min(1, Math.max(0, v))

/** The pointer (between thumb and index tips, mirrored once) and the pinch ratio of one hand. */
export function measureHand(h: TrackerHand, aspect: number): { x: number; y: number; pinch: number } | null {
  const lm = h.landmarks
  if (lm.length <= MIDDLE_MCP) return null
  const d = (a: { x: number; y: number }, b: { x: number; y: number }) => Math.hypot((a.x - b.x) * aspect, a.y - b.y)
  const palm = d(lm[WRIST], lm[MIDDLE_MCP])
  if (!(palm > 0)) return null
  const px = (lm[THUMB_TIP].x + lm[INDEX_TIP].x) / 2
  const py = (lm[THUMB_TIP].y + lm[INDEX_TIP].y) / 2
  const span = 1 - 2 * CAMERA_MARGIN
  return {
    x: clamp01((1 - px - CAMERA_MARGIN) / span),
    y: clamp01((py - CAMERA_MARGIN) / span),
    pinch: d(lm[THUMB_TIP], lm[INDEX_TIP]) / palm,
  }
}

/**
 * Gives each hand the id of the nearest hand in the previous frame (closest pairs first), and a
 * fresh id when there is none left. Never uses handedness or result order.
 */
export function assignHandIds<T extends { x: number; y: number }>(
  prev: readonly { id: string; x: number; y: number }[],
  hands: readonly T[],
  nextId: () => string,
): (T & { id: string })[] {
  const pairs: { i: number; j: number; d: number }[] = []
  hands.forEach((h, i) => prev.forEach((p, j) => pairs.push({ i, j, d: Math.hypot(h.x - p.x, h.y - p.y) })))
  pairs.sort((a, b) => a.d - b.d)
  const ids: (string | undefined)[] = hands.map(() => undefined)
  const used = new Set<number>()
  for (const { i, j } of pairs) {
    if (ids[i] !== undefined || used.has(j)) continue
    ids[i] = prev[j].id
    used.add(j)
  }
  return hands.map((h, i) => ({ ...h, id: ids[i] ?? nextId() }))
}
