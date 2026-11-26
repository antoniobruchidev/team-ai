import { describe, expect, it } from 'vitest'
import type { BodyFrame, BodyHand, Side } from '../moves/bodyTracker'
import { FEATURE_LEN, features, RIGHT_OFFSET } from '../moves/features'
import {
  ANY_MOVE_REFRACTORY_MS,
  createMoveMatcher,
  MATCH_COOLDOWN_MS,
  MATCH_MARGIN,
  type MoveMatch,
  type MoveMatcher,
  Smoother,
  SMOOTHING_TAU_MS,
  TRIM_MARGIN_STEPS,
  TRIM_MIN_STEPS,
} from '../moves/matcher'

// ---- a synthetic body ----------------------------------------------------------------------------
//
// Skeletons are built from a few joint parameters, the way a person moves, then noised: every
// example has its own length (±15%), speed profile, amplitude (±10%), place (±0.03) and landmark
// jitter, and the hands drop out now and then. The test moves share hand shapes and places on
// purpose: clockwise and counter-clockwise visit the same roll angles in opposite order, the two
// zooms are each other's reverse, and the idle stream rolls, curls, reaches and talks with both
// hands.

const FPS = 30

/** Small seeded generator (mulberry32), so a failure replays. */
function rng(seed: number) {
  let a = seed >>> 0
  const next = () => {
    a = (a + 0x6d2b79f5) >>> 0
    let t = a
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
  const gauss = () => Math.sqrt(-2 * Math.log(next() + 1e-12)) * Math.cos(2 * Math.PI * next())
  return { next, gauss, range: (lo: number, hi: number) => lo + (hi - lo) * next() }
}
type Rng = ReturnType<typeof rng>

interface HandParams {
  /** Wrist, image coordinates (mirrored, 0..1). */
  x: number
  y: number
  /** Wrist to middle-finger base, image units: bigger is nearer the screen. */
  size: number
  /** In-plane roll, radians, positive turns clockwise on screen. */
  roll: number
  /** Curl per finger, thumb first, 0 straight .. 1 fist. */
  curl: [number, number, number, number, number]
  /** Finger spread factor, 1 is relaxed. */
  spread: number
}

interface BodyParams {
  t: number
  left: HandParams | null
  right: HandParams | null
  /** Wrists when the hand is not drawn (arm-only moves). */
  leftWrist: [number, number]
  rightWrist: [number, number]
}

const FINGERS = [
  // base u, base v, base angle, segment lengths
  { u: -0.3, v: 0.25, a: -0.9, seg: [0.35, 0.3, 0.25] }, // thumb (CMC, MCP, IP, tip)
  { u: -0.3, v: 0.95, a: -0.12, seg: [0.42, 0.25, 0.2] },
  { u: -0.1, v: 1.0, a: 0, seg: [0.46, 0.28, 0.22] },
  { u: 0.1, v: 0.95, a: 0.12, seg: [0.42, 0.26, 0.2] },
  { u: 0.28, v: 0.85, a: 0.26, seg: [0.33, 0.2, 0.18] },
]

function handPts(h: HandParams, side: Side, r: Rng, jitter: number): Float32Array {
  const out = new Float32Array(63)
  const flip = side === 'right' ? 1 : -1 // pinky on the outside of each hand
  const cos = Math.cos(h.roll)
  const sin = Math.sin(h.roll)
  const put = (i: number, u: number, v: number, z: number) => {
    // hand frame: u across the palm, v up the fingers; image y grows downward
    const ix = u * flip
    const iy = -v
    out[i * 3] = h.x + (cos * ix - sin * iy) * h.size + r.gauss() * jitter
    out[i * 3 + 1] = h.y + (sin * ix + cos * iy) * h.size + r.gauss() * jitter
    out[i * 3 + 2] = z * h.size + r.gauss() * jitter
  }
  put(0, 0, 0, 0)
  FINGERS.forEach((f, fi) => {
    let u = f.u
    let v = f.v
    let z = 0
    const base = fi === 0 ? 1 : 5 + (fi - 1) * 4
    put(base, u, v, z)
    const a = f.a * h.spread
    let bend = 0
    for (let s = 0; s < 3; s++) {
      bend += h.curl[fi] * 1.1
      const len = f.seg[s]
      u += Math.sin(a) * Math.cos(bend) * len
      v += Math.cos(a) * Math.cos(bend) * len
      z -= Math.sin(bend) * len
      put(base + 1 + s, u, v, z)
    }
  })
  return out
}

function frame(b: BodyParams, r: Rng, jitter = 0.003, handDrop = 0): BodyFrame {
  const pose = new Float32Array(132)
  const world = new Float32Array(99)
  const set = (i: number, x: number, y: number, z: number) => {
    const jx = x + r.gauss() * jitter
    const jy = y + r.gauss() * jitter
    pose.set([jx, jy, z, 0.95], i * 4)
    world.set([(jx - 0.5) * 1.6, (jy - 0.95) * 1.6, z * 1.6], i * 3)
  }
  for (let i = 0; i < 33; i++) set(i, 0.5, 0.7, 0)
  set(0, 0.5, 0.25, 0) // nose
  set(11, 0.4, 0.45, 0)
  set(12, 0.6, 0.45, 0)
  const lw: [number, number, number] = b.left ? [b.left.x, b.left.y, -b.left.size] : [...b.leftWrist, -0.1]
  const rw: [number, number, number] = b.right ? [b.right.x, b.right.y, -b.right.size] : [...b.rightWrist, -0.1]
  set(15, ...lw)
  set(16, ...rw)
  set(13, (0.4 + lw[0]) / 2 - 0.03, (0.45 + lw[1]) / 2 + 0.06, lw[2] / 2)
  set(14, (0.6 + rw[0]) / 2 + 0.03, (0.45 + rw[1]) / 2 + 0.06, rw[2] / 2)
  set(23, 0.43, 0.95, 0)
  set(24, 0.57, 0.95, 0)
  const hands: BodyHand[] = []
  if (b.left && r.next() >= handDrop) hands.push({ id: 'h1', side: 'left', pts: handPts(b.left, 'left', r, jitter) })
  if (b.right && r.next() >= handDrop) hands.push({ id: 'h2', side: 'right', pts: handPts(b.right, 'right', r, jitter) })
  return { t: b.t, pose, world, hands, aspect: 4 / 3 }
}

const OPEN: HandParams['curl'] = [0.1, 0.15, 0.15, 0.2, 0.2]
const CLAW: HandParams['curl'] = [0.45, 0.55, 0.55, 0.55, 0.55]
const ELL: HandParams['curl'] = [0.05, 0.05, 0.9, 0.9, 0.9]
const restRight = (): HandParams => ({ x: 0.66, y: 0.6, size: 0.1, roll: 0, curl: [...OPEN], spread: 1 })
const restLeft = (): HandParams => ({ x: 0.34, y: 0.6, size: 0.1, roll: 0, curl: [...OPEN], spread: 1 })

/** A move: body parameters at progress p (0..1), given a per-performance variation. */
type MoveShape = (p: number, v: Variation) => Omit<BodyParams, 't'>
interface Variation {
  amp: number
  dx: number
  dy: number
  curl: number
}

const lerp = (a: number, b: number, p: number) => a + (b - a) * p
const arms = (l: [number, number], rr: [number, number]) => ({ leftWrist: l, rightWrist: rr })

const MOVES: Record<string, MoveShape> = {
  // turning the right hand clockwise on screen, then counter-clockwise: the same angles, reversed
  cw: (p, v) => ({
    left: null,
    right: { ...restRight(), x: 0.66 + v.dx, y: 0.58 + v.dy, roll: lerp(-0.7, 0.7, p) * v.amp, curl: CLAW.map((c) => c + v.curl) as HandParams['curl'], spread: 1.4 },
    ...arms([0.3, 0.8], [0.66, 0.58]),
  }),
  ccw: (p, v) => ({
    left: null,
    right: { ...restRight(), x: 0.66 + v.dx, y: 0.58 + v.dy, roll: lerp(0.7, -0.7, p) * v.amp, curl: CLAW.map((c) => c + v.curl) as HandParams['curl'], spread: 1.4 },
    ...arms([0.3, 0.8], [0.66, 0.58]),
  }),
  // the claw moving toward the screen: the palm grows and the wrist drifts in
  claw: (p, v) => ({
    left: null,
    right: { x: lerp(0.68, 0.6, p) + v.dx, y: 0.56 + v.dy, size: lerp(0.09, 0.09 + 0.07 * v.amp, p), roll: 0.1, curl: CLAW.map((c) => c + v.curl) as HandParams['curl'], spread: 1.5 },
    ...arms([0.3, 0.8], [0.66, 0.58]),
  }),
  // both hands as two corners of a square, spreading apart and closing in
  zoomIn: (p, v) => {
    const d = lerp(0.07, 0.07 + 0.16 * v.amp, p)
    return {
      left: { x: 0.5 - d + v.dx, y: 0.55 + d * 0.6 + v.dy, size: 0.1, roll: 0.5, curl: ELL.map((c) => c + v.curl) as HandParams['curl'], spread: 1.3 },
      right: { x: 0.5 + d + v.dx, y: 0.55 - d * 0.6 + v.dy, size: 0.1, roll: 0.5 + Math.PI, curl: ELL.map((c) => c + v.curl) as HandParams['curl'], spread: 1.3 },
      ...arms([0.4, 0.6], [0.6, 0.6]),
    }
  },
  zoomOut: (p, v) => MOVES.zoomIn(1 - p, v),
  // both arms pushing one side of the screen to the other; the hands are seen only now and then
  push: (p, v) => {
    const x = lerp(0.2, 0.2 + 0.55 * v.amp, p) + v.dx
    return {
      left: { ...restLeft(), x, y: 0.45 + v.dy, size: 0.11, curl: [0, 0, 0, 0, 0], roll: -0.3 },
      right: { ...restRight(), x: x + 0.18, y: 0.45 + v.dy, size: 0.11, curl: [0, 0, 0, 0, 0], roll: 0.3 },
      ...arms([x, 0.45], [x + 0.18, 0.45]),
    }
  },
}
// the same turns with the left hand: its index-to-pinky line points left, so its roll runs
// through ±π, where the angle wraps
MOVES.cwLeft = (p, v) => ({
  left: { ...restLeft(), x: 0.34 + v.dx, y: 0.58 + v.dy, roll: lerp(-0.7, 0.7, p) * v.amp, curl: CLAW.map((c) => c + v.curl) as HandParams['curl'], spread: 1.4 },
  right: null,
  ...arms([0.34, 0.58], [0.7, 0.8]),
})
MOVES.ccwLeft = (p, v) => MOVES.cwLeft(1 - p, v)
// a Pause move: the left hand rises open and flat (examples show no right hand)
MOVES.pause = (p, v) => ({
  left: { ...restLeft(), x: 0.3 + v.dx, y: lerp(0.78, 0.42, p) * v.amp + v.dy, roll: 0, curl: [0, 0, 0, 0, 0], spread: 1.3 },
  right: null,
  ...arms([0.3, lerp(0.78, 0.42, p)], [0.7, 0.8]),
})
const HAND_DROP: Record<string, number> = { push: 0.45 }

interface PerformOpts {
  frames?: number
  t0?: number
  hold?: number
  /** Frames held at the end (default: hold). */
  holdEnd?: number
  vary?: Partial<Variation>
  seed: number
  fps?: number
}

/** One performance (or one recorded example when hold is 0): hold the start, move, hold the end. */
function perform(name: string, o: PerformOpts): BodyFrame[] {
  const r = rng(o.seed)
  const shape = MOVES[name]
  const n = o.frames ?? Math.round(36 * r.range(0.85, 1.15))
  const gamma = r.range(0.8, 1.25)
  const v: Variation = { amp: r.range(0.9, 1.1), dx: r.range(-0.03, 0.03), dy: r.range(-0.03, 0.03), curl: 0, ...o.vary }
  const hold = o.hold ?? 0
  const dt = 1000 / (o.fps ?? FPS)
  const out: BodyFrame[] = []
  const total = hold + n + (o.holdEnd ?? hold)
  for (let i = 0; i < total; i++) {
    const s = Math.min(1, Math.max(0, (i - hold) / (n - 1)))
    const p = s ** gamma
    out.push(frame({ t: (o.t0 ?? 0) + i * dt, ...shape(p, v) }, r, 0.003, HAND_DROP[name] ?? 0.03))
  }
  return out
}

/** A move's poses from progress `from` to `to` over `frames` (a return stroke, for one). */
function stroke(name: string, from: number, to: number, frames: number, seed: number): BodyFrame[] {
  const r = rng(seed)
  const v: Variation = { amp: 1, dx: 0, dy: 0, curl: 0 }
  return Array.from({ length: frames }, (_, i) => {
    const s = i / (frames - 1)
    const eased = s * s * (3 - 2 * s) // a natural start and stop
    return frame({ t: (i * 1000) / FPS, ...MOVES[name](lerp(from, to, eased), v) }, r)
  })
}

/** Frames from body parameters per frame index. */
function custom(frames: number, at: (i: number) => Omit<BodyParams, 't'>, seed: number): BodyFrame[] {
  const r = rng(seed)
  return Array.from({ length: frames }, (_, i) => frame({ t: (i * 1000) / FPS, ...at(i) }, r))
}

/** Holding a move's pose at progress p. */
function still(name: string, p: number, frames: number, seed: number): BodyFrame[] {
  const r = rng(seed)
  const v: Variation = { amp: 1, dx: 0, dy: 0, curl: 0 }
  return Array.from({ length: frames }, (_, i) => frame({ t: (i * 1000) / FPS, ...MOVES[name](p, v) }, r))
}

/** Ordinary movement: talking with both hands, rolling and curling them, reaching forward. */
function idle(frames: number, seed: number, t0 = 0): BodyFrame[] {
  const r = rng(seed)
  const waves = Array.from({ length: 14 }, () => ({ f: r.range(0.15, 0.9), ph: r.range(0, 6.28) }))
  const w = (k: number, t: number) => Math.sin(2 * Math.PI * waves[k].f * t + waves[k].ph)
  const out: BodyFrame[] = []
  for (let i = 0; i < frames; i++) {
    const t = i / FPS
    const reach = Math.max(0, w(13, t)) ** 4 // now and then a hand goes for the cup
    const right: HandParams = {
      x: 0.66 + 0.06 * w(0, t) - 0.08 * reach,
      y: 0.6 + 0.05 * w(1, t),
      size: 0.1 + 0.015 * w(2, t) + 0.05 * reach,
      roll: 0.35 * w(3, t),
      curl: [0.2, 0.3, 0.3, 0.35, 0.35].map((c, k) => Math.max(0, c + 0.25 * w(4 + (k % 2), t))) as HandParams['curl'],
      spread: 1 + 0.3 * w(6, t),
    }
    const left: HandParams = {
      x: 0.34 + 0.06 * w(7, t),
      y: 0.62 + 0.05 * w(8, t),
      size: 0.1 + 0.015 * w(9, t),
      roll: 0.35 * w(10, t),
      curl: [0.2, 0.3, 0.3, 0.35, 0.35].map((c, k) => Math.max(0, c + 0.25 * w(11 + (k % 2), t))) as HandParams['curl'],
      spread: 1 + 0.3 * w(12, t),
    }
    out.push(frame({ t: t0 + t * 1000, left, right, ...arms([left.x, left.y], [right.x, right.y]) }, r, 0.003, 0.05))
  }
  return out
}

const examples = (name: string, count: number, seed: number, frames?: number) =>
  Array.from({ length: count }, (_, k) => perform(name, { seed: seed + k * 101, frames }))

const ALL = ['cw', 'ccw', 'claw', 'zoomIn', 'zoomOut', 'push']
const trainAll = (withIdle: boolean, count = 8) =>
  createMoveMatcher(
    ALL.map((id, i) => ({ id, examples: examples(id, count, 1000 * (i + 1)) })),
    withIdle ? idle(900, 77) : null,
  )

/** Feeds frames in order; returns every match with its frame time. */
function feed(m: MoveMatcher, frames: BodyFrame[]): { t: number; match: MoveMatch }[] {
  const fired: { t: number; match: MoveMatch }[] = []
  for (const f of frames) {
    const match = m.update(f)
    if (match) fired.push({ t: f.t, match })
  }
  return fired
}
/** Joins segments one after another in time. */
function seq(...parts: BodyFrame[][]): BodyFrame[] {
  const out: BodyFrame[] = []
  let t = 0
  for (const part of parts) {
    const base = part[0]?.t ?? 0
    for (const f of part) out.push({ ...f, t: t + (f.t - base) })
    t = out[out.length - 1].t + 1000 / FPS
  }
  return out
}
const ids = (fired: { match: MoveMatch }[]) => fired.map((x) => x.match.moveId)

// ---- tests ---------------------------------------------------------------------------------------

describe('features', () => {
  it('has one fixed length and survives missing parts', () => {
    const f = perform('zoomIn', { seed: 3 })[10]
    expect(features(f)).toHaveLength(FEATURE_LEN)
    const bare = features({ t: 0, pose: null, world: null, hands: [], aspect: 4 / 3 })
    expect(bare).toHaveLength(FEATURE_LEN)
    expect(Array.from(bare).every(Number.isFinite)).toBe(true)
    const noWorld = features({ ...f, world: null })
    expect(Array.from(noWorld).every(Number.isFinite)).toBe(true)
  })

  it('is not mirror-symmetric in the roll of a hand', () => {
    const cw = perform('cw', { seed: 5 })
    const a = features(cw[cw.length - 1])
    const b = features(perform('ccw', { seed: 5 })[cw.length - 1])
    let diff = 0
    for (let i = 0; i < a.length; i++) diff += Math.abs(a[i] - b[i])
    expect(diff).toBeGreaterThan(0.5)
  })
})

describe('createMoveMatcher', () => {
  const withIdle = trainAll(true)

  it('a_move_fires_once_on_a_performance_like_its_examples', () => {
    for (const [i, name] of ALL.entries()) {
      withIdle.reset()
      const fired = feed(withIdle, seq(idle(60, 500 + i), perform(name, { seed: 9000 + i, hold: 15 }), idle(60, 600 + i)))
      expect(ids(fired), name).toEqual([name])
    }
  })

  it('says which move the body came closest to, as a share of its threshold', () => {
    const m = trainAll(false)
    expect(m.nearest()).toBeNull()
    // half a clockwise turn: near cw, not yet under its threshold
    const half = perform('cw', { seed: 4242 }).slice(0, 12)
    for (const f of seq(idle(30, 31), half)) m.update(f)
    const near = m.nearest()
    expect(near?.moveId).toBe('cw')
    expect(near!.ratio).toBeGreaterThan(0)
    expect(Number.isFinite(near!.ratio)).toBe(true)
    // the runner-up it has to beat by the margin is another move, further off
    expect(near!.next?.moveId).not.toBe('cw')
    expect(near!.next!.ratio).toBeGreaterThanOrEqual(near!.ratio)
  })

  it('reports the hand that moved most and where it is', () => {
    withIdle.reset()
    const [hit] = feed(withIdle, seq(perform('claw', { seed: 4242, hold: 15 })))
    expect(hit.match.hand).toBe('right')
    expect(hit.match.at!.x).toBeGreaterThan(0.5)
    expect(hit.match.at!.y).toBeGreaterThan(0.2)
    expect(hit.match.at!.y).toBeLessThan(0.8)
    // and when the matched stretch began: before the fire, after the idle-free start
    expect(hit.match.fromT).not.toBeNull()
    expect(hit.match.fromT!).toBeGreaterThanOrEqual(0)
    expect(hit.match.fromT!).toBeLessThan(hit.t)
  })

  it('clockwise_never_fires_counter_clockwise', () => {
    let cw = 0
    for (let k = 0; k < 10; k++) {
      withIdle.reset()
      const fired = ids(feed(withIdle, seq(perform('cw', { seed: 7000 + k, hold: 15 }))))
      expect(fired).not.toContain('ccw')
      cw += fired.filter((x) => x === 'cw').length
    }
    expect(cw).toBeGreaterThanOrEqual(8)
  })

  it('counter_clockwise_never_fires_clockwise', () => {
    let ccw = 0
    for (let k = 0; k < 10; k++) {
      withIdle.reset()
      const fired = ids(feed(withIdle, seq(perform('ccw', { seed: 7100 + k, hold: 15 }))))
      expect(fired).not.toContain('cw')
      ccw += fired.filter((x) => x === 'ccw').length
    }
    expect(ccw).toBeGreaterThanOrEqual(8)
  })

  it('idle_movement_fires_nothing_with_an_idle_recording', () => {
    for (const seed of [11, 12, 13]) {
      withIdle.reset()
      expect(ids(feed(withIdle, idle(1800, seed)))).toEqual([])
    }
  })

  it('idle movement fires nothing without an idle recording either', () => {
    const strict = trainAll(false)
    expect(ids(feed(strict, idle(1800, 14)))).toEqual([])
  })

  it('without_an_idle_recording_thresholds_are_stricter', () => {
    const strict = trainAll(false)
    // the same clockwise turn, done with the fingers more and more off the examples' claw
    const firesWith: number[] = []
    const firesWithout: number[] = []
    for (let k = 0; k <= 16; k++) {
      const perf = seq(perform('cw', { seed: 8100 + k, hold: 15, vary: { curl: k * 0.03, amp: 1, dx: 0, dy: 0 } }))
      withIdle.reset()
      strict.reset()
      if (ids(feed(withIdle, perf)).includes('cw')) firesWith.push(k)
      if (ids(feed(strict, perf)).includes('cw')) firesWithout.push(k)
    }
    // everything the strict matcher accepts the idle-backed one accepts too, and a borderline more
    expect(firesWithout.every((k) => firesWith.includes(k))).toBe(true)
    expect(firesWith.length).toBeGreaterThan(firesWithout.length)
    expect(firesWithout).toContain(0)
  })

  it('two_similar_moves_below_the_margin_fire_neither', () => {
    expect(MATCH_MARGIN).toBeLessThan(1)
    const perf = seq(perform('cw', { seed: 5150, hold: 15 }))
    const alone = createMoveMatcher([{ id: 'a', examples: examples('cw', 8, 300) }], idle(900, 77))
    expect(ids(feed(alone, perf))).toEqual(['a'])
    const twins = createMoveMatcher(
      [
        { id: 'a', examples: examples('cw', 8, 300) },
        { id: 'b', examples: examples('cw', 8, 400) },
      ],
      idle(900, 77),
    )
    expect(ids(feed(twins, perf))).toEqual([])
  })

  it('a move left out of the allowed set neither fires nor stands in the way of the others', () => {
    const perf = seq(perform('cw', { seed: 5150, hold: 15 }))
    const twins = createMoveMatcher(
      [
        { id: 'a', examples: examples('cw', 8, 300) },
        { id: 'b', examples: examples('cw', 8, 400) },
      ],
      idle(900, 77),
    )
    const fired: string[] = []
    for (const f of perf) {
      const match = twins.update(f, new Set(['a']))
      if (match) fired.push(match.moveId)
    }
    expect(fired).toEqual(['a'])
    // and the readout names only the allowed moves
    expect(twins.nearest()?.next?.moveId ?? null).not.toBe('b')
    twins.reset()
    let any = false
    for (const f of perf) if (twins.update(f, new Set())) any = true
    expect(any).toBe(false)
    expect(twins.nearest()).toBeNull()
  })

  it('the_cooldown_stops_a_double_fire', () => {
    expect(MATCH_COOLDOWN_MS).toBeGreaterThanOrEqual(1000)
    withIdle.reset()
    // zoom in twice back to back (the second a little quicker), then once more after a rest
    const frames = seq(
      perform('zoomIn', { seed: 61, frames: 36 }),
      perform('zoomIn', { seed: 62, frames: 30 }),
      still('zoomIn', 0, 60, 63), // a rest, hands held where a zoom in starts
      perform('zoomIn', { seed: 64, frames: 36, hold: 10 }),
    )
    const fired = feed(withIdle, frames).filter((x) => x.match.moveId === 'zoomIn')
    expect(fired).toHaveLength(2)
    expect(fired[1].t - fired[0].t).toBeGreaterThanOrEqual(MATCH_COOLDOWN_MS)
  })

  it('frames without a body or a needed hand never match and never crash', () => {
    withIdle.reset()
    const perf = seq(perform('zoomIn', { seed: 71, hold: 15 }))
    const noLeft = perf.map((f) => ({ ...f, hands: f.hands.filter((h) => h.side !== 'left') }))
    expect(ids(feed(withIdle, noLeft))).not.toContain('zoomIn')
    withIdle.reset()
    const noBody = perf.map((f) => ({ ...f, pose: null, world: null }))
    expect(ids(feed(withIdle, noBody))).toEqual([])
    withIdle.reset()
    expect(feed(withIdle, perf.map((f) => ({ t: f.t, pose: null, world: null, hands: [], aspect: 4 / 3 })))).toEqual([])
  })

  it('examples with different hand counts per frame still train', () => {
    // the push examples drop each hand 45% of the time; clockwise examples drop 3%
    withIdle.reset()
    expect(ids(feed(withIdle, seq(perform('push', { seed: 81, hold: 15 }))))).toEqual(['push'])
    const ragged = createMoveMatcher(
      [{ id: 'cw', examples: examples('cw', 6, 90).map((ex, k) => ex.map((f, i) => ((i + k) % 7 === 0 ? { ...f, hands: [] } : f))) }],
      idle(900, 77),
    )
    expect(ids(feed(ragged, seq(perform('cw', { seed: 91, hold: 15 }))))).toEqual(['cw'])
  })

  it('a move with fewer than two usable examples never fires', () => {
    const one = createMoveMatcher(
      [
        { id: 'cw', examples: examples('cw', 1, 90) },
        { id: 'claw', examples: [perform('claw', { seed: 1 }), perform('claw', { seed: 2 }).map((f) => ({ ...f, pose: null, world: null }))] },
      ],
      idle(900, 77),
    )
    expect(ids(feed(one, seq(perform('cw', { seed: 91, hold: 15 }), perform('claw', { seed: 92, hold: 15 }))))).toEqual([])
    const [cw, claw] = one.report()
    expect(cw).toMatchObject({ moveId: 'cw', usable: 1, threshold: Infinity, idleNearest: null, outlierExamples: [], reverseOf: [] })
    expect(claw).toMatchObject({ moveId: 'claw', usable: 1, threshold: Infinity })
  })

  it('the return stroke after a turn does not fire the opposite turn', () => {
    expect(ANY_MOVE_REFRACTORY_MS).toBe(700)
    for (const [turn, back] of [
      ['cw', 'ccw'],
      ['ccw', 'cw'],
    ]) {
      for (const to of [0.5, 0]) {
        // back to neutral (half the range) or all the way, as fast as the turn or 1.5 times slower
        for (const slow of [1, 1.25, 1.5]) {
          withIdle.reset()
          const seed = 6000 + to * 10 + slow * 100
          const frames = seq(
            idle(30, seed),
            perform(turn, { seed, hold: 15, holdEnd: 2, frames: 36 }),
            stroke(turn, 1, to, Math.round(36 * slow), seed + 1),
            still(turn, to, 30, seed + 2),
          )
          expect(ids(feed(withIdle, frames)), `${turn} back ${to} x${slow}`).toEqual([turn])
        }
      }
      // the opposite turn done on purpose, after a pause, still fires
      withIdle.reset()
      const frames = seq(perform(turn, { seed: 6500, hold: 15, frames: 36 }), still(turn, 1, 30, 6501), perform(back, { seed: 6502, hold: 15, frames: 36 }))
      expect(ids(feed(withIdle, frames))).toEqual([turn, back])
    }
  })

  it('one sloppy example does not set the threshold', () => {
    const clean = examples('cw', 7, 1300)
    const sloppy = perform('cw', { seed: 1399, vary: { amp: 0.5 } })
    const m = createMoveMatcher([{ id: 'cw', examples: [...clean, sloppy] }], idle(900, 77))
    const [rep] = m.report()
    expect(rep.usable).toBe(8)
    expect(rep.outlierExamples).toEqual([7])
    expect(rep.threshold).toBeLessThan(rep.looWorst)
    const cleanOnly = createMoveMatcher([{ id: 'cw', examples: clean }], idle(900, 77)).report()[0]
    expect(rep.threshold).toBeLessThan(cleanOnly.threshold * 1.3)
    // a turn as small as the sloppy one is a near miss, and idle stays quiet
    expect(ids(feed(m, seq(perform('cw', { seed: 1400, hold: 15, vary: { amp: 0.5 } }))))).toEqual([])
    m.reset()
    expect(ids(feed(m, idle(1800, 15)))).toEqual([])
    m.reset()
    expect(ids(feed(m, seq(perform('cw', { seed: 1401, hold: 15 }))))).toEqual(['cw'])
  })

  it('finds each move\'s reverse', () => {
    const rep = Object.fromEntries(withIdle.report().map((r) => [r.moveId, r.reverseOf]))
    expect(rep.ccw).toContain('cw')
    expect(rep.cw).toContain('ccw')
    expect(rep.zoomOut).toContain('zoomIn')
    expect(rep.zoomIn).toContain('zoomOut')
    expect(rep.claw).not.toContain('cw')
    expect(rep.claw).not.toContain('ccw')
    expect(rep.cw).not.toContain('claw')
    expect(rep.push).toEqual([])
  })

  it('a drag: claw in, turn, move the hand, turn back at once', () => {
    // the turn's end pose carried away and back with the roll held, then the release within 0.2 s
    const v: Variation = { amp: 1, dx: 0, dy: 0, curl: 0 }
    for (const [k, carry, pause] of [
      [0, 30, 0],
      [1, 45, 6],
      [2, 38, 3],
      [3, 42, 0],
    ]) {
      withIdle.reset()
      const dx = 0.12 + 0.02 * k
      const frames = seq(
        perform('claw', { seed: 3100 + k, hold: 10, frames: 36 }),
        still('claw', 1, 15, 3150 + k),
        perform('cw', { seed: 3200 + k, hold: 10, frames: 36, vary: v }),
        // carried out and back at full speed right up to the stop (no slowing down to rest first)
        custom(carry, (i) => MOVES.cw(1, { ...v, dx: dx * Math.sin((Math.PI * i) / (carry - 1)) }), 3300 + k),
        ...(pause ? [custom(pause, () => MOVES.cw(1, v), 3400 + k)] : []),
        perform('ccw', { seed: 3500 + k, hold: 0, holdEnd: 15, frames: 36, vary: v }),
      )
      expect(ids(feed(withIdle, frames)), `case ${k}`).toEqual(['claw', 'cw', 'ccw'])
    }
  })

  it('a release done far from where it was recorded still fires', () => {
    for (const [dx, dy] of [
      [-0.1, 0],
      [-0.2, 0],
      [-0.3, 0],
      [0, -0.15],
    ]) {
      let hits = 0
      for (let k = 0; k < 10; k++) {
        withIdle.reset()
        const fired = ids(feed(withIdle, seq(perform('ccw', { seed: 4100 + k * 17, hold: 15, vary: { dx, dy } }))))
        expect(fired, `${dx},${dy} ${k}`).not.toContain('cw')
        hits += fired.filter((x) => x === 'ccw').length
      }
      expect(hits, `${dx},${dy}`).toBeGreaterThanOrEqual(9)
    }
  })

  it('claw, turn, drag 0.3 of the width in about a second, release at once', () => {
    const v: Variation = { amp: 1, dx: 0, dy: 0, curl: 0 }
    for (const [k, pause] of [
      [0, 0],
      [1, 3],
      [2, 6],
    ]) {
      withIdle.reset()
      const frames = seq(
        perform('claw', { seed: 4300 + k, hold: 10, frames: 36 }),
        still('claw', 1, 15, 4350 + k),
        perform('cw', { seed: 4400 + k, hold: 10, frames: 36, vary: v }),
        custom(30, (i) => MOVES.cw(1, { ...v, dx: (-0.3 * i) / 29 }), 4500 + k),
        ...(pause ? [custom(pause, () => MOVES.cw(1, { ...v, dx: -0.3 }), 4600 + k)] : []),
        perform('ccw', { seed: 4700 + k, hold: 0, holdEnd: 15, frames: 36, vary: { ...v, dx: -0.3 } }),
      )
      expect(ids(feed(withIdle, frames)), `case ${k}`).toEqual(['claw', 'cw', 'ccw'])
    }
  })

  it('a move that is not a reverse waits only the refractory', () => {
    const m = createMoveMatcher(
      [
        { id: 'cw', examples: examples('cw', 8, 1000) },
        { id: 'ccw', examples: examples('ccw', 8, 2000) },
        { id: 'pause', examples: examples('pause', 8, 2500) },
      ],
      idle(900, 77),
    )
    const v: Variation = { amp: 1, dx: 0, dy: 0, curl: 0 }
    const grab = seq(perform('cw', { seed: 3600, hold: 10, frames: 36, vary: v }))
    const fired = feed(m, grab)
    expect(ids(fired)).toEqual(['cw'])
    // the grab hand keeps moving and wobbling its roll (never at rest); 0.8 s after the grab fired
    // the left hand starts the Pause move
    const lead = 24 + (grab.length - 1 - Math.round(fired[0].t / (1000 / FPS)))
    const p = (i: number) => Math.min(1, Math.max(0, (i - lead) / 35))
    const both = custom(lead + 36 + 15, (i) => {
      const right = MOVES.cw(1, { ...v, dx: 0.004 * i }).right!
      return {
        ...MOVES.pause(p(i), v),
        right: { ...right, roll: right.roll + 0.25 * Math.sin(i / 3) },
        rightWrist: [right.x, right.y],
      }
    }, 3700)
    const later = feed(m, seq(grab, both).slice(grab.length))
    expect(ids(later)).toEqual(['pause'])
    expect(later[0].t - fired[0].t).toBeGreaterThan(ANY_MOVE_REFRACTORY_MS)
  })

  it('smoothing is the same over time at 15 and 30 fps', () => {
    const at = (fps: number) => {
      const sm = new Smoother()
      const out = new Map<number, [number, number]>()
      const v = new Float32Array(FEATURE_LEN)
      v[RIGHT_OFFSET] = 1
      for (let i = 0; i * (1000 / fps) <= 600; i++) {
        const t = i * (1000 / fps)
        v[RIGHT_OFFSET + 11] = t > 0 ? 1 : 0 // a step in the palm roll at t = 0
        out.set(Math.round(t), [t, sm.push(v, t)[RIGHT_OFFSET + 11]])
      }
      return out
    }
    const slow = at(15)
    const fast = at(30)
    for (const [key, [t, x]] of slow) {
      expect(fast.get(key)![1]).toBeCloseTo(x, 5)
      expect(x).toBeCloseTo(t > 0 ? 1 - Math.exp(-t / SMOOTHING_TAU_MS) : 0, 5)
    }
    expect(slow.size).toBeGreaterThan(8)
  })

  it('reports an idle recording that looks like a move', () => {
    const busy = seq(idle(200, 21), perform('cw', { seed: 22 }), idle(200, 23), perform('cw', { seed: 24 }), idle(200, 25))
    const m = createMoveMatcher(
      [
        { id: 'cw', examples: examples('cw', 8, 1000) },
        { id: 'zoomIn', examples: examples('zoomIn', 8, 4000) },
      ],
      busy,
    )
    const [cw, zoom] = m.report()
    expect(cw.conflictsWithIdle).toBe(true)
    expect(cw.idleNearest! * 0.8).toBeLessThan(cw.looWorst)
    expect(zoom.conflictsWithIdle).toBe(false)
    expect(zoom.idleNearest).not.toBeNull()
    expect(zoom.outlierExamples).toEqual([])
    expect(createMoveMatcher([{ id: 'cw', examples: examples('cw', 8, 1000) }], null).report()[0]).toMatchObject({ idleNearest: null, conflictsWithIdle: false })
  })

  it('the same physical turn matches at 16:9 and 4:3', () => {
    // a 16:9 camera sees the same body narrower in x (as a fraction of the width)
    const squeeze = (f: BodyFrame, aspect: number, k = (4 / 3) / (16 / 9)): BodyFrame => {
      const pose = f.pose!.slice()
      for (let i = 0; i < 33; i++) {
        pose[i * 4] = 0.5 + (pose[i * 4] - 0.5) * k
        pose[i * 4 + 2] *= k
      }
      const hands = f.hands.map((h) => {
        const pts = h.pts.slice()
        for (let i = 0; i < 21; i++) {
          pts[i * 3] = 0.5 + (pts[i * 3] - 0.5) * k
          pts[i * 3 + 2] *= k
        }
        return { ...h, pts }
      })
      return { ...f, pose, hands, aspect }
    }
    const perf = seq(perform('cw', { seed: 1500, hold: 15 }))
    const wide = perf.map((f) => squeeze(f, 16 / 9))
    const a = features(perf[30])
    const b = features(wide[30])
    const c = features({ ...wide[30], aspect: 4 / 3 }) // the same frame read with the wrong aspect
    const gap = (x: Float32Array, y: Float32Array) => Math.max(...Array.from(x, (v, i) => Math.abs(v - y[i])))
    expect(gap(a, b)).toBeLessThan(1e-4)
    expect(gap(a, c)).toBeGreaterThan(0.05)
    withIdle.reset()
    expect(ids(feed(withIdle, wide))).toEqual(['cw'])
    // a frame without an aspect reads as 4:3
    const { aspect: _, ...bare } = perf[30]
    void _
    expect(gap(features(bare as BodyFrame), a)).toBe(0)
  })

  it('a left-hand turn is told from its reverse across the angle wrap', () => {
    const m = createMoveMatcher(
      [
        { id: 'cwLeft', examples: examples('cwLeft', 8, 2100) },
        { id: 'ccwLeft', examples: examples('ccwLeft', 8, 2200) },
        { id: 'cw', examples: examples('cw', 8, 1000) },
      ],
      idle(900, 77),
    )
    for (const [name, reverse] of [
      ['cwLeft', 'ccwLeft'],
      ['ccwLeft', 'cwLeft'],
    ]) {
      let hits = 0
      for (let k = 0; k < 10; k++) {
        m.reset()
        const fired = feed(m, seq(perform(name, { seed: 2300 + k * 13 + name.length, hold: 15 })))
        // never the reverse; a miss is allowed (recognition favours missing a move)
        expect(ids(fired), `${name} ${k}`).not.toContain(reverse)
        for (const x of fired) expect(x.match.hand).toBe('left')
        hits += ids(fired).filter((x) => x === name).length
      }
      expect(hits, name).toBeGreaterThanOrEqual(8)
    }
  })

  it('is not fooled by the frame rate', () => {
    withIdle.reset()
    expect(ids(feed(withIdle, seq(perform('claw', { seed: 95, hold: 10, fps: 20 }))))).toEqual(['claw'])
  })

  it('stillHeld follows the hands of the last match', () => {
    withIdle.reset()
    const perf = seq(perform('zoomIn', { seed: 333, hold: 15 }))
    expect(withIdle.stillHeld('zoomIn', perf[0])).toBe(false)
    const fired = feed(withIdle, perf)
    expect(ids(fired)).toEqual(['zoomIn'])
    const last = perf[perf.length - 1]
    expect(withIdle.stillHeld('zoomIn', last)).toBe(true)
    expect(withIdle.stillHeld('cw', last)).toBe(false)
    const at = (dt: number, hands = last.hands) => ({ ...last, t: last.t + dt, hands })
    // a one-frame dropout of a hand is still held
    expect(withIdle.stillHeld('zoomIn', at(33, last.hands.filter((h) => h.side === 'left')))).toBe(true)
    // back with a new tracker id: found by its side
    const renamed = last.hands.map((h) => ({ ...h, id: h.id + 'x' }))
    expect(withIdle.stillHeld('zoomIn', at(66, renamed))).toBe(true)
    // gone for longer than HAND_HOLD_STEPS steps: no longer held
    expect(withIdle.stillHeld('zoomIn', at(400, renamed.filter((h) => h.side === 'left')))).toBe(false)
    // the hands open flat: no longer the corners of a square
    const open = frame({ t: last.t + 433, left: restLeft(), right: restRight(), ...arms([0.34, 0.6], [0.66, 0.6]) }, rng(1))
    expect(withIdle.stillHeld('zoomIn', open)).toBe(false)
    // a body-only move is never held
    withIdle.reset()
    const push = seq(perform('push', { seed: 81, hold: 15 }))
    expect(ids(feed(withIdle, push))).toEqual(['push'])
    expect(withIdle.stillHeld('push', push[push.length - 1])).toBe(false)
    withIdle.reset()
    expect(withIdle.stillHeld('zoomIn', last)).toBe(false)
  })

  it('training_ten_examples_of_six_moves_takes_under_one_second', () => {
    const moves = ALL.map((id, i) => ({ id, examples: examples(id, 10, 50 * i, 120) }))
    const quiet = idle(900, 5)
    const start = performance.now()
    const m = createMoveMatcher(moves, quiet)
    const took = performance.now() - start
    expect(took).toBeLessThan(1000)
    // and a frame is cheap
    const live = idle(300, 6)
    const s2 = performance.now()
    feed(m, live)
    expect((performance.now() - s2) / live.length).toBeLessThan(5)
  })
})

// ---- examples as the recorder stores them --------------------------------------------------------
//
// The recorder keeps a fixed 3 s window: the owner stands still, does the move, stands still again.
// Training trims each example to its moving part, so these give what trimmed examples give.

/** Recorded examples: still for `hold` frames, the move, still for `holdEnd` frames. */
const heldExamples = (name: string, count: number, seed: number, hold = 15, holdEnd = 20) =>
  Array.from({ length: count }, (_, k) => perform(name, { seed: seed + k * 101, hold, holdEnd }))
const trainHeld = (withIdle: boolean, count = 8) =>
  createMoveMatcher(
    ALL.map((id, i) => ({ id, examples: heldExamples(id, count, 1000 * (i + 1)) })),
    withIdle ? idle(900, 77) : null,
  )

/**
 * Fire time minus the end of the move's motion, in ms, over 30 performances of the six moves
 * (null: it did not fire), with how many fired and the median and p90 of those that did.
 */
function latency(m: MoveMatcher) {
  const out: (number | null)[] = []
  for (let k = 0; k < 30; k++) {
    const name = ALL[k % ALL.length]
    m.reset()
    const hold = 15
    const frames = perform(name, { seed: 5200 + k * 7, hold, holdEnd: 30, frames: 36 })
    const end = ((hold + 36 - 1) * 1000) / FPS
    const hit = feed(m, frames).find((x) => x.match.moveId === name)
    out.push(hit ? hit.t - end : null)
  }
  const got = out.filter((x): x is number => x !== null).sort((a, b) => a - b)
  const q = (p: number) => got[Math.min(got.length - 1, Math.floor(p * got.length))]
  return { fired: got.length, median: q(0.5), p90: q(0.9) }
}

describe('trained on examples with stillness before and after', () => {
  const held = trainHeld(true)

  it('trimming keeps a margin and never cuts below its floor', () => {
    expect(TRIM_MARGIN_STEPS).toBeGreaterThanOrEqual(1)
    expect(TRIM_MARGIN_STEPS).toBeLessThanOrEqual(2)
    expect(TRIM_MIN_STEPS).toBe(3)
  })

  it('each move fires once on a performance like its examples', () => {
    for (const [i, name] of ALL.entries()) {
      held.reset()
      const fired = feed(held, seq(idle(60, 500 + i), perform(name, { seed: 9000 + i, hold: 15 }), idle(60, 600 + i)))
      expect(ids(fired), name).toEqual([name])
    }
  })

  it('idle movement fires nothing, with an idle recording or without', () => {
    for (const seed of [11, 12, 13]) {
      held.reset()
      expect(ids(feed(held, idle(1800, seed))), `seed ${seed}`).toEqual([])
    }
    expect(ids(feed(trainHeld(false), idle(1800, 14)))).toEqual([])
  })

  it('clockwise and counter-clockwise are never confused', () => {
    let cw = 0
    let ccw = 0
    for (let k = 0; k < 10; k++) {
      held.reset()
      const a = ids(feed(held, seq(perform('cw', { seed: 7000 + k, hold: 15 }))))
      expect(a, `cw ${k}`).not.toContain('ccw')
      cw += a.filter((x) => x === 'cw').length
      held.reset()
      const b = ids(feed(held, seq(perform('ccw', { seed: 7100 + k, hold: 15 }))))
      expect(b, `ccw ${k}`).not.toContain('cw')
      ccw += b.filter((x) => x === 'ccw').length
    }
    expect(cw).toBeGreaterThanOrEqual(8)
    expect(ccw).toBeGreaterThanOrEqual(8)
  })

  it('the return stroke after a turn fires nothing', () => {
    for (const [turn] of [['cw'], ['ccw']]) {
      for (const to of [0.5, 0]) {
        for (const slow of [1, 1.25, 1.5]) {
          held.reset()
          const seed = 6000 + to * 10 + slow * 100
          const frames = seq(
            idle(30, seed),
            perform(turn, { seed, hold: 15, holdEnd: 2, frames: 36 }),
            stroke(turn, 1, to, Math.round(36 * slow), seed + 1),
            still(turn, to, 30, seed + 2),
          )
          expect(ids(feed(held, frames)), `${turn} back ${to} x${slow}`).toEqual([turn])
        }
      }
    }
  })

  it('claw, turn, drag, release fires in order', () => {
    const v: Variation = { amp: 1, dx: 0, dy: 0, curl: 0 }
    for (const [k, pause] of [
      [0, 0],
      [1, 3],
      [2, 6],
    ]) {
      held.reset()
      const frames = seq(
        perform('claw', { seed: 4300 + k, hold: 10, frames: 36 }),
        still('claw', 1, 15, 4350 + k),
        perform('cw', { seed: 4400 + k, hold: 10, frames: 36, vary: v }),
        custom(30, (i) => MOVES.cw(1, { ...v, dx: (-0.3 * i) / 29 }), 4500 + k),
        ...(pause ? [custom(pause, () => MOVES.cw(1, { ...v, dx: -0.3 }), 4600 + k)] : []),
        perform('ccw', { seed: 4700 + k, hold: 0, holdEnd: 15, frames: 36, vary: { ...v, dx: -0.3 } }),
      )
      expect(ids(feed(held, frames)), `case ${k}`).toEqual(['claw', 'cw', 'ccw'])
    }
  })

  it('fires as soon after the move as trimmed examples do', () => {
    // trimmed examples (hold 0): median +67 ms, p90 +200 ms at 30 fps; untrimmed held ones were
    // +533 and +733
    for (const [label, m] of [
      ['held', held],
      ['hold 0', trainAll(true)],
    ] as const) {
      const l = latency(m)
      expect(l.fired, label).toBe(30)
      expect(l.median, label).toBeLessThanOrEqual(70)
      expect(l.p90, label).toBeLessThanOrEqual(205)
    }
  })

  it('zoomOut still fires most of the time without an idle recording', () => {
    const m = trainHeld(false)
    let hits = 0
    for (let k = 0; k < 20; k++) {
      m.reset()
      hits += ids(feed(m, seq(perform('zoomOut', { seed: 9300 + k * 11, hold: 15 })))).filter((x) => x === 'zoomOut').length
    }
    expect(hits).toBeGreaterThanOrEqual(15) // 17 of 20 (untrimmed held examples: 4)
  })
})
