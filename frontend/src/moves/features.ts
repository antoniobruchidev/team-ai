/**
 * One BodyFrame as a fixed-length feature vector, for the move matcher.
 *
 * Platform-free on purpose (no DOM, React or MediaPipe): a native app should port it as is.
 *
 * Layout (FEATURE_LEN = 56), every block zero when its part is missing:
 *   [0]        body present (1/0)
 *   [1..12]    left elbow, right elbow, left wrist, right wrist (pose 13, 14, 15, 16), x y z each,
 *              relative to the shoulder midpoint and divided by the shoulder width. World
 *              landmarks when present (distance-invariant), else the image pose.
 *   [13..32]   the owner's left hand, HAND_BLOCK values (below)
 *   [33..52]   the owner's right hand
 *   [53]       both hands present (1/0)
 *   [54..55]   right wrist minus left wrist, x y, in image shoulder widths (how far apart the
 *              hands are, wherever they are)
 * A hand block (offsets from its start):
 *   +0         present (1/0)
 *   +1..5      curl per finger, thumb first: 1 − (base-to-tip distance / finger chain length);
 *              0 straight, about 0.6 curled
 *   +6..9      spread: angles (radians) between neighbouring fingers' first segments
 *   +10..11    palm roll: cos, sin of the image-plane angle from the index base to the pinky base.
 *              Signed (it is an angle, not a distance), so clockwise and counter-clockwise turns
 *              run opposite ways through it
 *   +12..14    palm normal (wrist→index base × wrist→pinky base, unit length), signed too
 *   +15        palm size (wrist to middle base) over image shoulder width: grows toward the screen
 *   +16        mean hand z
 *   +17..18    wrist x, y from the image shoulder midpoint, in image shoulder widths
 *   +19        thumb tip to index tip over palm size
 * Image points are 0..1 of each side of the camera image; x and z are multiplied by the frame's
 * aspect (width over height, DEFAULT_ASPECT when missing) so angles and distances are the same
 * whatever the camera's shape. World points are metres and need no correction.
 * Without a pose the hand's size and position use a nominal shoulder (FALLBACK_SHOULDER at the
 * image centre); the matcher never matches a frame without a pose anyway.
 */
import type { BodyFrame } from './bodyTracker'

export const BODY_OFFSET = 1
export const BODY_LEN = 12
export const HAND_BLOCK = 20
export const LEFT_OFFSET = BODY_OFFSET + BODY_LEN
export const RIGHT_OFFSET = LEFT_OFFSET + HAND_BLOCK
export const PAIR_OFFSET = RIGHT_OFFSET + HAND_BLOCK
export const PAIR_LEN = 3
export const FEATURE_LEN = PAIR_OFFSET + PAIR_LEN
/** Offsets inside a hand block. */
export const HAND_F = { present: 0, curl: 1, spread: 6, roll: 10, normal: 12, size: 15, z: 16, wrist: 17, pinch: 19 } as const
/** The hand-shape values (curl, spread, pinch) the matcher's stillHeld compares. */
export const SHAPE_OFFSETS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 19] as const

/** Shoulder width (image heights) assumed without a pose. */
export const FALLBACK_SHOULDER = 0.4
/** The camera aspect (width over height) assumed when a frame does not say. */
export const DEFAULT_ASPECT = 4 / 3

const L_SHOULDER = 11
const R_SHOULDER = 12
const BODY_POINTS = [13, 14, 15, 16]
// MediaPipe hand: 0 wrist; thumb 1-4, index 5-8, middle 9-12, ring 13-16, pinky 17-20
const FINGER_BASE = [1, 5, 9, 13, 17]
const WRIST = 0
const INDEX_MCP = 5
const MIDDLE_MCP = 9
const PINKY_MCP = 17
const THUMB_TIP = 4
const INDEX_TIP = 8

/** The frame's camera width over height; DEFAULT_ASPECT when it is missing or not a number. */
export function aspectOf(f: BodyFrame): number {
  const a = (f as { aspect?: unknown }).aspect
  return typeof a === 'number' && Number.isFinite(a) && a > 0 ? a : DEFAULT_ASPECT
}

function bodyBlock(f: BodyFrame, out: Float32Array, aspect: number): void {
  const src = f.world ?? f.pose
  if (!src) return
  const stride = f.world ? 3 : 4
  // image x and z are fractions of the width: times the aspect, they share y's unit
  const sx = f.world ? 1 : aspect
  const px = (i: number, k: number) => src[i * stride + k] * (k === 1 ? 1 : sx)
  const mx = (px(L_SHOULDER, 0) + px(R_SHOULDER, 0)) / 2
  const my = (px(L_SHOULDER, 1) + px(R_SHOULDER, 1)) / 2
  const mz = (px(L_SHOULDER, 2) + px(R_SHOULDER, 2)) / 2
  const w = Math.hypot(px(L_SHOULDER, 0) - px(R_SHOULDER, 0), px(L_SHOULDER, 1) - px(R_SHOULDER, 1), px(L_SHOULDER, 2) - px(R_SHOULDER, 2))
  if (!(w > 1e-6)) return
  out[0] = 1
  BODY_POINTS.forEach((p, j) => {
    out[BODY_OFFSET + j * 3] = (px(p, 0) - mx) / w
    out[BODY_OFFSET + j * 3 + 1] = (px(p, 1) - my) / w
    out[BODY_OFFSET + j * 3 + 2] = (px(p, 2) - mz) / w
  })
}

function handBlock(pts: Float32Array, shoulder: { x: number; y: number; w: number }, out: Float32Array, o: number, aspect: number): void {
  const x = (i: number) => pts[i * 3] * aspect
  const y = (i: number) => pts[i * 3 + 1]
  const z = (i: number) => pts[i * 3 + 2] * aspect
  const d3 = (a: number, b: number) => Math.hypot(x(a) - x(b), y(a) - y(b), z(a) - z(b))
  const d2 = (a: number, b: number) => Math.hypot(x(a) - x(b), y(a) - y(b))
  out[o] = 1
  FINGER_BASE.forEach((b, k) => {
    const chain = d3(b, b + 1) + d3(b + 1, b + 2) + d3(b + 2, b + 3)
    out[o + HAND_F.curl + k] = chain > 1e-9 ? 1 - d3(b, b + 3) / chain : 0
  })
  for (let k = 0; k < 4; k++) {
    // first segment of each finger (thumb: MCP→IP, others base→PIP)
    const a = k === 0 ? 2 : FINGER_BASE[k]
    const b = FINGER_BASE[k + 1]
    const ax = x(a + 1) - x(a), ay = y(a + 1) - y(a), az = z(a + 1) - z(a)
    const bx = x(b + 1) - x(b), by = y(b + 1) - y(b), bz = z(b + 1) - z(b)
    const n = Math.hypot(ax, ay, az) * Math.hypot(bx, by, bz)
    out[o + HAND_F.spread + k] = n > 1e-12 ? Math.acos(Math.max(-1, Math.min(1, (ax * bx + ay * by + az * bz) / n))) : 0
  }
  const rx = x(PINKY_MCP) - x(INDEX_MCP)
  const ry = y(PINKY_MCP) - y(INDEX_MCP)
  const rl = Math.hypot(rx, ry)
  if (rl > 1e-9) {
    out[o + HAND_F.roll] = rx / rl
    out[o + HAND_F.roll + 1] = ry / rl
  }
  const ux = x(INDEX_MCP) - x(WRIST), uy = y(INDEX_MCP) - y(WRIST), uz = z(INDEX_MCP) - z(WRIST)
  const vx = x(PINKY_MCP) - x(WRIST), vy = y(PINKY_MCP) - y(WRIST), vz = z(PINKY_MCP) - z(WRIST)
  const nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx
  const nl = Math.hypot(nx, ny, nz)
  if (nl > 1e-12) {
    out[o + HAND_F.normal] = nx / nl
    out[o + HAND_F.normal + 1] = ny / nl
    out[o + HAND_F.normal + 2] = nz / nl
  }
  const palm = d2(WRIST, MIDDLE_MCP)
  out[o + HAND_F.size] = palm / shoulder.w
  let zs = 0
  for (let i = 0; i < 21; i++) zs += z(i)
  out[o + HAND_F.z] = zs / 21
  out[o + HAND_F.wrist] = (x(WRIST) - shoulder.x) / shoulder.w
  out[o + HAND_F.wrist + 1] = (y(WRIST) - shoulder.y) / shoulder.w
  out[o + HAND_F.pinch] = palm > 1e-9 ? d2(THUMB_TIP, INDEX_TIP) / palm : 0
}

/**
 * The image-space shoulder midpoint and width, x in units of the image height (x times the
 * aspect); FALLBACK_SHOULDER at the centre without a pose.
 */
export function imageShoulder(f: BodyFrame, aspect = aspectOf(f)): { x: number; y: number; w: number } {
  const p = f.pose
  if (p) {
    const lx = p[L_SHOULDER * 4] * aspect
    const rx = p[R_SHOULDER * 4] * aspect
    const w = Math.hypot(lx - rx, p[L_SHOULDER * 4 + 1] - p[R_SHOULDER * 4 + 1])
    if (w > 1e-6) return { x: (lx + rx) / 2, y: (p[L_SHOULDER * 4 + 1] + p[R_SHOULDER * 4 + 1]) / 2, w }
  }
  return { x: 0.5 * aspect, y: 0.5, w: FALLBACK_SHOULDER }
}

/** The feature vector of one frame (layout in the header). Missing parts leave zeros. */
export function features(f: BodyFrame): Float32Array {
  const out = new Float32Array(FEATURE_LEN)
  const aspect = aspectOf(f)
  bodyBlock(f, out, aspect)
  const shoulder = imageShoulder(f, aspect)
  let seenLeft = false
  let seenRight = false
  for (const h of f.hands) {
    if (h.pts.length < 63) continue
    if (h.side === 'left' && !seenLeft) {
      seenLeft = true
      handBlock(h.pts, shoulder, out, LEFT_OFFSET, aspect)
    } else if (h.side === 'right' && !seenRight) {
      seenRight = true
      handBlock(h.pts, shoulder, out, RIGHT_OFFSET, aspect)
    }
  }
  if (seenLeft && seenRight) {
    out[PAIR_OFFSET] = 1
    out[PAIR_OFFSET + 1] = out[RIGHT_OFFSET + HAND_F.wrist] - out[LEFT_OFFSET + HAND_F.wrist]
    out[PAIR_OFFSET + 2] = out[RIGHT_OFFSET + HAND_F.wrist + 1] - out[LEFT_OFFSET + HAND_F.wrist + 1]
  }
  for (let i = 0; i < out.length; i++) if (!Number.isFinite(out[i])) out[i] = 0
  return out
}
