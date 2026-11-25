/**
 * Recognises the owner's own moves from their recorded examples (5–10 per move), by template
 * matching: no model is trained, the examples are the model.
 *
 * Platform-free on purpose (no DOM, React or MediaPipe; time comes from the frames), so a native
 * app can port it.
 *
 * How:
 * - Frames are resampled onto a fixed STEP_MS clock (the first frame in each step; a gap of up to
 *   MAX_FILL_STEPS repeats it, a longer gap or time going back starts over), so examples and live
 *   frames compare at the same rate whatever the camera's frame rate. A hand lost for up to
 *   HAND_HOLD_STEPS keeps its last values. Frames without a pose are left out of examples and end
 *   any live alignment in progress.
 * - Each example becomes a template: its steps' feature vectors (features.ts). A move uses the
 *   body, each hand its examples show in at least PART_USE_FRACTION of their steps, and the two
 *   hands' spacing when it uses both. Frame distance is the mean over those parts of the part's
 *   weighted Euclidean distance (positions weigh POSITION_WEIGHT: where a move is done matters
 *   less than its shape), MISSING_COST when one side lacks the part.
 * - Live matching is open-begin DTW (SPRING): for each template, one DP column per live step gives
 *   the best alignment of the whole template ending now, starting anywhere; a non-diagonal step
 *   costs WARP_PENALTY extra. The cost is the path sum over the template length. An alignment
 *   counts only when the live stretch is within ±WINDOW_SLACK of the template's length.
 * - A move's threshold comes from leave-one-out: each example matched against the others; the
 *   worst of those nearest distances times LOO_SLACK. With an idle ("not a move") recording, it is
 *   also capped at IDLE_GUARD times the move's nearest idle stretch, and the IDLE_WINDOWS_PER_MOVE
 *   idle stretches nearest to the move become its rival templates. Without one, the threshold is
 *   multiplied by NO_IDLE_STRICTNESS. Distances are then compared divided by their own move's
 *   threshold, so moves using different parts compare fairly.
 * - A move arms when its distance is under its threshold, the frame shows the hands it uses and its
 *   cooldown (MATCH_COOLDOWN_MS) is over; it fires on the first step its distance stops falling,
 *   if that best distance is at most MATCH_MARGIN times the second best: the lowest of every other
 *   move and of its own idle rivals over the last MARGIN_SPAN_STEPS. Firing restarts every
 *   alignment, so one performance fires one move once.
 */
import type { BodyFrame, Side } from './bodyTracker'
import { BODY_LEN, BODY_OFFSET, FEATURE_LEN, features, HAND_BLOCK, HAND_F, LEFT_OFFSET, PAIR_LEN, PAIR_OFFSET, RIGHT_OFFSET, SHAPE_OFFSETS } from './features'

/** The resampling clock: 15 steps a second. */
export const STEP_MS = 1000 / 15
/** A gap of up to this many steps repeats the last frame; a longer one starts over. */
export const MAX_FILL_STEPS = 4
/** A hand lost for up to this many steps keeps its last values (tracking flickers). */
export const HAND_HOLD_STEPS = 3
/** A live stretch may be this much shorter or longer than the template it matches. */
export const WINDOW_SLACK = 0.3
/** Best distance over second best (other moves and idle stretches) must be at most this. */
export const MATCH_MARGIN = 0.8
/** The second best is the lowest over this many recent steps, not just this one. */
export const MARGIN_SPAN_STEPS = 8
/** The same move cannot fire again within this long. */
export const MATCH_COOLDOWN_MS = 1500
/** The threshold is the worst leave-one-out distance times this. */
export const LOO_SLACK = 1.25
/** Without an idle recording the threshold is multiplied by this. */
export const NO_IDLE_STRICTNESS = 0.8
/** With an idle recording the threshold is at most this times the move's nearest idle stretch. */
export const IDLE_GUARD = 0.8
/** Idle stretches kept per move as rivals for the margin. */
export const IDLE_WINDOWS_PER_MOVE = 12
/** A hand (or the body) takes part in a move when its examples show it this often. */
export const PART_USE_FRACTION = 0.75
/** A part's distance when one frame has it and the other does not. */
export const MISSING_COST = 1.5
/** Where things are (body joints, wrists) weighs this much against hand shape and roll. */
export const POSITION_WEIGHT = 0.3
/** Extra cost of a DTW step that holds one side still. */
export const WARP_PENALTY = 0.05
/** A move needs this many usable examples (at least 3 steps each, with a pose) to fire at all. */
export const MIN_EXAMPLES = 2
/** stillHeld: the shape may stray this much beyond the examples' own spread... */
export const HOLD_SLACK = 1.25
/** ...and at least this far from their mean shape. */
export const HOLD_MIN_RADIUS = 0.15

export interface MoveMatch {
  moveId: string
  hand: Side | null
  at: { x: number; y: number } | null
}

export interface MoveMatcher {
  /** Feeds one frame; returns the move it completes, if any. */
  update(f: BodyFrame): MoveMatch | null
  /** True while the hands that made the last match of moveId are tracked and still in its shape. */
  stillHeld(moveId: string, f: BodyFrame): boolean
  /** Forgets the live stream, cooldowns and last matches. */
  reset(): void
}

export interface MoveExamples {
  id: string
  examples: BodyFrame[][]
}

// ---- parts and distance --------------------------------------------------------------------------

/** Which parts a move uses: body, left hand, right hand, the two hands' spacing. */
type Parts = [boolean, boolean, boolean, boolean]
const PART_BLOCKS: [number, number, number][] = [
  // flag index, first value, value count
  [0, BODY_OFFSET, BODY_LEN],
  [LEFT_OFFSET, LEFT_OFFSET + 1, HAND_BLOCK - 1],
  [RIGHT_OFFSET, RIGHT_OFFSET + 1, HAND_BLOCK - 1],
  [PAIR_OFFSET, PAIR_OFFSET + 1, PAIR_LEN - 1],
]
/** Blocks that keep their last values for HAND_HOLD_STEPS when lost. */
const HELD_BLOCKS = [1, 2, 3]

const WEIGHTS = (() => {
  const w = new Float32Array(FEATURE_LEN).fill(1)
  for (let i = BODY_OFFSET; i < BODY_OFFSET + BODY_LEN; i++) w[i] = POSITION_WEIGHT
  for (const o of [LEFT_OFFSET, RIGHT_OFFSET]) w[o + HAND_F.wrist] = w[o + HAND_F.wrist + 1] = POSITION_WEIGHT
  return w
})()

function frameDist(a: Float32Array, b: Float32Array, parts: Parts): number {
  let sum = 0
  let n = 0
  for (let p = 0; p < 4; p++) {
    if (!parts[p]) continue
    n++
    const [flag, from, len] = PART_BLOCKS[p]
    const pa = a[flag] > 0
    const pb = b[flag] > 0
    if (pa && pb) {
      let s = 0
      for (let i = from; i < from + len; i++) {
        const d = (a[i] - b[i]) * WEIGHTS[i]
        s += d * d
      }
      sum += Math.sqrt(s)
    } else if (pa !== pb) sum += MISSING_COST
  }
  return n ? sum / n : Infinity
}

// ---- resampling ----------------------------------------------------------------------------------

/**
 * Frames to feature steps on the STEP_MS clock. push returns null for a frame in an already filled
 * step, else the step's features (lost hands held for HAND_HOLD_STEPS), the raw features, how many
 * steps it fills, and whether the stream starts over (a long gap or time going back).
 */
class Track {
  private last: number | null = null
  private held: (Float32Array | null)[] = [null, null, null, null]
  private age = [0, 0, 0, 0]
  reset() {
    this.last = null
    this.held = [null, null, null, null]
  }
  push(f: BodyFrame): { v: Float32Array; raw: Float32Array; copies: number; restart: boolean } | null {
    const slot = Math.floor(f.t / STEP_MS)
    let copies = 1
    let restart = false
    if (this.last !== null) {
      const d = slot - this.last
      if (d === 0) return null
      if (d > 0 && d <= MAX_FILL_STEPS) copies = d
      else {
        restart = true
        this.held = [null, null, null, null]
      }
    }
    this.last = slot
    const raw = features(f)
    const v = raw.slice()
    for (const p of HELD_BLOCKS) {
      const [flag, , len] = PART_BLOCKS[p]
      if (v[flag] > 0) {
        this.held[p] = raw.slice(flag, flag + len + 1)
        this.age[p] = 0
      } else if (this.held[p] && this.age[p] < HAND_HOLD_STEPS) {
        v.set(this.held[p]!, flag)
        this.age[p] += copies
      }
    }
    return { v, raw, copies, restart }
  }
}

/** Frames to runs of steps: a frame without a pose or a long gap splits the run. */
function toRuns(frames: BodyFrame[]): { v: Float32Array[]; raw: Float32Array[] }[] {
  const track = new Track()
  const runs: { v: Float32Array[]; raw: Float32Array[] }[] = [{ v: [], raw: [] }]
  const split = () => {
    if (runs[runs.length - 1].v.length) runs.push({ v: [], raw: [] })
  }
  for (const f of frames) {
    if (!f.pose) {
      track.reset()
      split()
      continue
    }
    const r = track.push(f)
    if (!r) continue
    if (r.restart) split()
    const run = runs[runs.length - 1]
    for (let k = 0; k < r.copies; k++) {
      run.v.push(r.v)
      run.raw.push(r.raw)
    }
  }
  return runs.filter((r) => r.v.length >= 3)
}

// ---- open-begin DTW ------------------------------------------------------------------------------

interface Template {
  feats: Float32Array[]
  minLen: number
  maxLen: number
}

const template = (feats: Float32Array[]): Template => ({
  feats,
  minLen: Math.max(2, Math.ceil(feats.length * (1 - WINDOW_SLACK))),
  maxLen: Math.floor(feats.length * (1 + WINDOW_SLACK)),
})

/** One template's DP column over a live stream (SPRING). */
class Spring {
  private readonly d: Float64Array
  private readonly s: Float64Array
  readonly tpl: Template
  private readonly parts: Parts
  constructor(tpl: Template, parts: Parts) {
    this.tpl = tpl
    this.parts = parts
    this.d = new Float64Array(tpl.feats.length).fill(Infinity)
    this.s = new Float64Array(tpl.feats.length)
  }
  reset() {
    this.d.fill(Infinity)
  }
  /** Advances by live step j; returns the cost of the whole template ending here and its start. */
  step(v: Float32Array, j: number): { cost: number; start: number } {
    const { d, s } = this
    const feats = this.tpl.feats
    const L = feats.length
    let diagD = 0
    let diagS = 0
    for (let i = 0; i < L; i++) {
      const oldD = d[i]
      const oldS = s[i]
      let best: number
      let st: number
      if (i === 0) {
        best = 0
        st = j
      } else {
        best = diagD
        st = diagS
        if (oldD + WARP_PENALTY < best) {
          best = oldD + WARP_PENALTY
          st = oldS
        }
        if (d[i - 1] + WARP_PENALTY < best) {
          best = d[i - 1] + WARP_PENALTY
          st = s[i - 1]
        }
      }
      d[i] = best + frameDist(feats[i], v, this.parts)
      s[i] = st
      diagD = oldD
      diagS = oldS
    }
    return { cost: d[L - 1] / L, start: s[L - 1] }
  }
  /** Like step, but Infinity when the live stretch is outside the template's length window. */
  stepValid(v: Float32Array, j: number): { cost: number; start: number } {
    const r = this.step(v, j)
    const len = j - r.start + 1
    return len >= this.tpl.minLen && len <= this.tpl.maxLen ? r : { cost: Infinity, start: r.start }
  }
}

// ---- training ------------------------------------------------------------------------------------

interface ShapeModel {
  side: Side
  centroid: Float32Array
  radius: number
}

interface Move {
  id: string
  parts: Parts
  /** Distances are divided by this: 1 is the edge of a match. Infinity: the move cannot fire. */
  threshold: number
  springs: Spring[]
  rivals: Spring[]
  shapes: ShapeModel[]
}

const SIDES: [Side, number, number][] = [
  ['left', LEFT_OFFSET, 1],
  ['right', RIGHT_OFFSET, 2],
]

function shapeOf(v: Float32Array, offset: number): Float32Array {
  const out = new Float32Array(SHAPE_OFFSETS.length)
  SHAPE_OFFSETS.forEach((o, k) => (out[k] = v[offset + o]))
  return out
}
const dist = (a: Float32Array, b: Float32Array) => {
  let s = 0
  for (let i = 0; i < a.length; i++) s += (a[i] - b[i]) ** 2
  return Math.sqrt(s)
}

function train(m: MoveExamples, idleRuns: Float32Array[][] | null): Move {
  // an example's runs are joined: a frame without a pose is left out, not a reason to drop it
  const exs = m.examples
    .map((e) => {
      const runs = toRuns(e)
      return { v: runs.flatMap((r) => r.v), raw: runs.flatMap((r) => r.raw) }
    })
    .filter((e) => e.v.length >= 3)
  const raw = exs.flatMap((e) => e.raw)
  const share = (flag: number) => (raw.length ? raw.filter((v) => v[flag] > 0).length / raw.length : 0)
  const left = share(LEFT_OFFSET) >= PART_USE_FRACTION
  const right = share(RIGHT_OFFSET) >= PART_USE_FRACTION
  const parts: Parts = [true, left, right, left && right]
  const templates = exs.map((e) => template(e.v))
  const move: Move = { id: m.id, parts, threshold: Infinity, springs: templates.map((t) => new Spring(t, parts)), rivals: [], shapes: [] }
  if (exs.length < MIN_EXAMPLES) return move

  // leave-one-out: each example against the others, the whole template ending at its end
  let worst = 0
  exs.forEach((query, qi) => {
    let nearest = Infinity
    templates.forEach((tpl, ti) => {
      if (ti === qi) return
      const sp = new Spring(tpl, parts)
      let cost = Infinity
      query.v.forEach((v, j) => (cost = sp.step(v, j).cost))
      nearest = Math.min(nearest, cost)
    })
    worst = Math.max(worst, nearest)
  })
  let threshold = worst * LOO_SLACK

  if (idleRuns) {
    // the move's templates over the idle stream: the nearest idle stretches become its rivals
    const found: { cost: number; start: number; end: number; run: number }[] = []
    idleRuns.forEach((run, ri) => {
      for (const tpl of templates) {
        const sp = new Spring(tpl, parts)
        run.forEach((v, j) => {
          const r = sp.stepValid(v, j)
          if (r.cost < Infinity) found.push({ cost: r.cost, start: r.start, end: j, run: ri })
        })
      }
    })
    found.sort((a, b) => a.cost - b.cost)
    if (found.length) threshold = Math.min(threshold, found[0].cost * IDLE_GUARD)
    const picked: typeof found = []
    for (const c of found) {
      if (picked.length >= IDLE_WINDOWS_PER_MOVE) break
      if (picked.some((p) => p.run === c.run && c.start <= p.end && p.start <= c.end)) continue
      picked.push(c)
    }
    move.rivals = picked.map((p) => new Spring(template(idleRuns[p.run].slice(p.start, p.end + 1)), parts))
  } else threshold *= NO_IDLE_STRICTNESS
  move.threshold = Math.max(threshold, 1e-6)

  for (const [side, offset, part] of SIDES) {
    if (!parts[part]) continue
    const shapes = raw.filter((v) => v[offset] > 0).map((v) => shapeOf(v, offset))
    const centroid = new Float32Array(SHAPE_OFFSETS.length)
    for (const sh of shapes) sh.forEach((x, k) => (centroid[k] += x / shapes.length))
    const spread = shapes.reduce((mx, sh) => Math.max(mx, dist(sh, centroid)), 0)
    move.shapes.push({ side, centroid, radius: Math.max(HOLD_MIN_RADIUS, spread * HOLD_SLACK) })
  }
  return move
}

// ---- live ----------------------------------------------------------------------------------------

const handOf = (f: BodyFrame, side: Side) => f.hands.find((h) => h.side === side && h.pts.length >= 63)
const clamp01 = (v: number) => Math.min(1, Math.max(0, v))
const POSE_WRIST: Record<Side, number> = { left: 15, right: 16 }
const BOTH: Side[] = ['left', 'right']

/** The hand that travelled most over the matched frames, and where it is now. */
function mover(window: BodyFrame[], parts: Parts): Pick<MoveMatch, 'hand' | 'at'> {
  const now = window[window.length - 1]
  const used = BOTH.filter((_, i) => parts[i + 1])
  let sides = (used.length ? used : BOTH).filter((s) => handOf(now, s))
  const fromHands = sides.length > 0
  if (!fromHands) sides = now.pose ? BOTH : []
  if (!sides.length) return { hand: null, at: null }
  const pos = (f: BodyFrame, s: Side): [number, number] | null => {
    if (fromHands) {
      const h = handOf(f, s)
      return h ? [h.pts[0], h.pts[1]] : null
    }
    return f.pose ? [f.pose[POSE_WRIST[s] * 4], f.pose[POSE_WRIST[s] * 4 + 1]] : null
  }
  let best: Side = sides[0]
  let bestTravel = -1
  for (const s of sides) {
    let travel = 0
    let prev: [number, number] | null = null
    for (const f of window) {
      const p = pos(f, s)
      if (!p) continue
      if (prev) travel += Math.hypot(p[0] - prev[0], p[1] - prev[1])
      prev = p
    }
    if (travel > bestTravel) {
      bestTravel = travel
      best = s
    }
  }
  if (fromHands) {
    const h = handOf(now, best)!.pts
    // the #48 pointer: between the thumb and index tips
    return { hand: best, at: { x: clamp01((h[4 * 3] + h[8 * 3]) / 2), y: clamp01((h[4 * 3 + 1] + h[8 * 3 + 1]) / 2) } }
  }
  const p = pos(now, best)!
  return { hand: best, at: { x: clamp01(p[0]), y: clamp01(p[1]) } }
}

/** A move under its threshold, waiting for its distance to stop falling before it fires. */
interface Armed {
  r: number
  match: MoveMatch
  hands: { side: Side; id: string }[]
}

/** The lowest of the last MARGIN_SPAN_STEPS values. */
class Recent {
  private readonly v = new Float64Array(MARGIN_SPAN_STEPS).fill(Infinity)
  private i = 0
  push(x: number) {
    this.v[this.i++ % MARGIN_SPAN_STEPS] = x
  }
  min() {
    let m = Infinity
    for (const x of this.v) if (x < m) m = x
    return m
  }
  reset() {
    this.v.fill(Infinity)
  }
}

export function createMoveMatcher(moves: MoveExamples[], idle: BodyFrame[] | null): MoveMatcher {
  const runs = idle ? toRuns(idle).map((r) => r.v) : []
  const trained = moves.map((m) => train(m, runs.length ? runs : null))
  const capacity = Math.max(2, ...trained.flatMap((m) => m.springs.map((s) => s.tpl.maxLen + 1)))
  const track = new Track()
  const history: BodyFrame[] = new Array(capacity)
  const recent = trained.map(() => new Recent())
  const recentRival = trained.map(() => new Recent())
  const armed: (Armed | null)[] = trained.map(() => null)
  const lastFire = new Map<string, number>()
  const lastMatch = new Map<string, { side: Side; id: string }[]>()
  let j = -1

  const restartAlignments = () => {
    for (const m of trained) for (const sp of [...m.springs, ...m.rivals]) sp.reset()
    armed.fill(null)
  }
  const resetLive = () => {
    restartAlignments()
    for (const r of [...recent, ...recentRival]) r.reset()
    track.reset()
  }

  return {
    update(f) {
      if (!f.pose) {
        resetLive()
        return null
      }
      const step = track.push(f)
      if (!step) return null
      if (step.restart) restartAlignments()
      const r = trained.map(() => ({ r: Infinity, start: 0 }))
      for (let k = 0; k < step.copies; k++) {
        j++
        history[j % capacity] = f
        trained.forEach((m, mi) => {
          let best = { cost: Infinity, start: j }
          for (const sp of m.springs) {
            const c = sp.stepValid(step.v, j)
            if (c.cost < best.cost) best = c
          }
          let rival = Infinity
          for (const sp of m.rivals) rival = Math.min(rival, sp.stepValid(step.v, j).cost)
          // a move without a threshold (too few examples) never comes near a match
          const scale = Number.isFinite(m.threshold) ? m.threshold : 0
          r[mi] = { r: best.cost / scale, start: best.start }
          recent[mi].push(r[mi].r)
          recentRival[mi].push(rival / scale)
        })
      }

      // arm moves under their threshold; a move whose distance stopped falling is ready
      const ready: number[] = []
      trained.forEach((m, mi) => {
        const fired = lastFire.get(m.id)
        const ok =
          r[mi].r <= 1 &&
          (!m.parts[1] || handOf(f, 'left') !== undefined) &&
          (!m.parts[2] || handOf(f, 'right') !== undefined) &&
          (fired === undefined || f.t - fired >= MATCH_COOLDOWN_MS)
        const a = armed[mi]
        if (ok && (!a || r[mi].r < a.r)) {
          const window: BodyFrame[] = []
          for (let i = Math.max(r[mi].start, j - capacity + 1); i <= j; i++) window.push(history[i % capacity])
          armed[mi] = {
            r: r[mi].r,
            match: { moveId: m.id, ...mover(window, m.parts) },
            hands: m.shapes.map((s) => ({ side: s.side, id: handOf(f, s.side)!.id })),
          }
        } else if (a) ready.push(mi)
      })
      ready.sort((a, b) => armed[a]!.r - armed[b]!.r)
      for (const mi of ready) {
        const a = armed[mi]!
        armed[mi] = null
        let second = recentRival[mi].min()
        trained.forEach((_, oi) => {
          if (oi !== mi) second = Math.min(second, recent[oi].min())
        })
        if (!(a.r <= MATCH_MARGIN * second)) continue
        // one performance fires one move: every alignment so far is spent
        restartAlignments()
        lastFire.set(a.match.moveId, f.t)
        lastMatch.set(a.match.moveId, a.hands)
        return a.match
      }
      return null
    },

    stillHeld(moveId, f) {
      const held = lastMatch.get(moveId)
      const move = trained.find((m) => m.id === moveId)
      if (!held || !held.length || !move) return false
      return held.every(({ side, id }) => {
        const h = f.hands.find((x) => x.id === id && x.side === side && x.pts.length >= 63)
        const model = move.shapes.find((s) => s.side === side)
        if (!h || !model) return false
        const offset = side === 'left' ? LEFT_OFFSET : RIGHT_OFFSET
        return dist(shapeOf(features({ ...f, hands: [h] }), offset), model.centroid) <= model.radius
      })
    },

    reset() {
      resetLive()
      j = -1
      lastFire.clear()
      lastMatch.clear()
    },
  }
}
