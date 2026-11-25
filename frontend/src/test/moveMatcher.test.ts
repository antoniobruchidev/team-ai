import { describe, expect, it } from 'vitest'
import type { BodyFrame, BodyHand, Side } from '../moves/bodyTracker'
import { FEATURE_LEN, features } from '../moves/features'
import { createMoveMatcher, MATCH_COOLDOWN_MS, MATCH_MARGIN, type MoveMatch, type MoveMatcher } from '../moves/matcher'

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
  return { t: b.t, pose, world, hands }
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
const HAND_DROP: Record<string, number> = { push: 0.45 }

interface PerformOpts {
  frames?: number
  t0?: number
  hold?: number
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
  const total = hold * 2 + n
  for (let i = 0; i < total; i++) {
    const s = Math.min(1, Math.max(0, (i - hold) / (n - 1)))
    const p = s ** gamma
    out.push(frame({ t: (o.t0 ?? 0) + i * dt, ...shape(p, v) }, r, 0.003, HAND_DROP[name] ?? 0.03))
  }
  return out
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

const ALL = Object.keys(MOVES)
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
    const bare = features({ t: 0, pose: null, world: null, hands: [] })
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

  it('reports the hand that moved most and where it is', () => {
    withIdle.reset()
    const [hit] = feed(withIdle, seq(perform('claw', { seed: 4242, hold: 15 })))
    expect(hit.match.hand).toBe('right')
    expect(hit.match.at!.x).toBeGreaterThan(0.5)
    expect(hit.match.at!.y).toBeGreaterThan(0.2)
    expect(hit.match.at!.y).toBeLessThan(0.8)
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
    expect(feed(withIdle, perf.map((f) => ({ t: f.t, pose: null, world: null, hands: [] })))).toEqual([])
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
    // one hand gone
    expect(withIdle.stillHeld('zoomIn', { ...last, hands: last.hands.filter((h) => h.side === 'left') })).toBe(false)
    // the hands open flat: no longer the corners of a square
    const open = frame({ t: last.t + 33, left: restLeft(), right: restRight(), ...arms([0.34, 0.6], [0.66, 0.6]) }, rng(1))
    expect(withIdle.stillHeld('zoomIn', open)).toBe(false)
    // another tracked hand in the same shape is not the one that made the move
    expect(withIdle.stillHeld('zoomIn', { ...last, hands: last.hands.map((h) => ({ ...h, id: h.id + 'x' })) })).toBe(false)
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
