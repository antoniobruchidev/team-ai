// Edge geometry, kept free of React so it can be unit-tested.

/** Horizontal stub an edge keeps straight as it leaves or enters a handle. */
export const LOOP_PAD = 24
/** Clearance between the lower card's bottom edge and a loop's horizontal run. */
export const LOOP_GAP = 32
/** Extra depth and inset for each further loop sharing a corridor, so overlapping loops stay apart. */
export const LANE_GAP = 14
const R = 8 // corner radius

/**
 * A plain bezier from source to target only works when the target lies to the right of the
 * source. Otherwise the curve runs back through the cards at handle height, where it is both
 * hidden and unclickable (nodes sit above the edge layer).
 */
export function isBackward(sourceX: number, targetX: number): boolean {
  return targetX <= sourceX + 2 * LOOP_PAD
}

/**
 * Orthogonal loop with rounded corners: out of the source to the right, down to `belowY`,
 * left along it, up beside the target, and into the target from the left.
 */
export function loopPath(sx: number, sy: number, tx: number, ty: number, belowY: number, lane = 0): string {
  const x1 = sx + LOOP_PAD + lane * LANE_GAP
  const x2 = tx - LOOP_PAD - lane * LANE_GAP
  belowY += lane * LANE_GAP
  return [
    `M${sx},${sy}`,
    `H${x1 - R}`,
    `Q${x1},${sy} ${x1},${sy + R}`,
    `V${belowY - R}`,
    `Q${x1},${belowY} ${x1 - R},${belowY}`,
    `H${x2 + R}`,
    `Q${x2},${belowY} ${x2},${belowY - R}`,
    `V${ty + R}`,
    `Q${x2},${ty} ${x2 + R},${ty}`,
    `H${tx}`,
  ].join(' ')
}

/** Where a label would sit on a loop: the middle of its horizontal run. */
export function loopLabel(sx: number, tx: number, belowY: number, lane = 0): { x: number; y: number } {
  return { x: (sx + tx) / 2, y: belowY + lane * LANE_GAP }
}
