/**
 * The body tracker: MediaPipe's Pose Landmarker (one body) and Hand Landmarker (two hands) on the
 * same camera frame, in the browser, GPU (WebGL) first.
 *
 * One of each per page. Every createFromOptions appends MediaPipe's WASM loader <script> and
 * compiles a fresh module (found in #48), so the page makes one pose and one
 * hand landmarker, keeps them, and sessions borrow them: a borrowed tracker's close() frees
 * nothing. The first load picks the delegate. GPU creation that throws, a first GPU detect that
 * throws (a WebGL error), or DETECT_FAILURES_TO_SWITCH GPU detects failing in a row later, frees
 * both GPU landmarkers and recreates both on the CPU, once per page, reported through `report`;
 * at no time are two landmarkers of a kind alive. When the CPU cannot be made, or
 * DETECT_FAILURES_TO_SWITCH CPU detects fail in a row, the page's tracking is dead: detect throws
 * TrackingLost (the session ends as tracker-failed) and borrowing it again throws, until reload.
 * A first load that fails on both delegates is forgotten, so the next start tries again.
 * Timestamps handed to each landmarker are kept strictly increasing whoever borrows it.
 *
 * Speed floor: each borrowed tracker times its detections (pose + hands, wall clock). When full
 * frame detection averages above SLOW_DETECT_MS over DETECT_WINDOW_MS it switches to
 * hands-around-pose: the video is cropped into one square tile per pose wrist the pose can see
 * (side by side on one canvas), the hand landmarker runs once on that canvas, and its points are
 * mapped back into the full frame. The crop mode holds for CROP_HOLD_MS, then probes the full
 * frame for a window: under FAST_DETECT_MS it stays on the full frame, else it crops again for
 * twice the hold (up to CROP_HOLD_MAX_MS). A slow camera with fast detection never crops.
 *
 * Output (BodyFrame): pose 33×[x,y,z,visibility], world 33×[x,y,z] metres hip-centred, hands
 * 21×[x,y,z], all Float32Array. Image points are mirrored once and mapped to 0..1 of the usable
 * camera area (CAMERA_MARGIN, as the #48 pointer), not clamped, so a point near the edge may fall
 * a little outside 0..1; z is divided by the same span as x. World x is negated, so world and
 * image agree on left and right. Hand ids are the #48 ones (measureHand pointer, assignHandIds),
 * and a hand's side is the owner's hand: the nearer visible pose wrist, else MediaPipe's
 * handedness swapped (it assumes a mirrored selfie image; ours is not mirrored), else the side of
 * the screen it is on.
 */
import { assignHandIds, CAMERA_MARGIN, measureHand, type TrackedFrame, type TrackerHand } from '../gestures/hands'

export type Delegate = 'GPU' | 'CPU'
export type Side = 'left' | 'right'

export interface BodyHand {
  id: string
  side: Side
  /** 21×[x,y,z], mirrored, 0..1 of the usable area. */
  pts: Float32Array
}

export interface BodyFrame {
  t: number
  /** 33×[x,y,z,visibility], mirrored, 0..1 of the usable area; null without a body. */
  pose: Float32Array | null
  /** Pose world landmarks: 33×[x,y,z] metres, hip-centred, x mirrored; null without a body. */
  world: Float32Array | null
  hands: BodyHand[]
  /** The camera image's width over height (x and y are each 0..1 of their own side). */
  aspect: number
}

export const POSE_LEN = 132
export const WORLD_LEN = 99
export const HAND_LEN = 63
const POSE_POINTS = 33

/** Pose landmark ids (MediaPipe's 33-point body model). */
export const POSE_ID = {
  leftShoulder: 11,
  rightShoulder: 12,
  leftWrist: 15,
  rightWrist: 16,
  leftIndex: 19,
  rightIndex: 20,
} as const

/** The window the frame rate is measured over. */
export const FPS_WINDOW_MS = 2000
/** The window detection time is averaged over. */
export const DETECT_WINDOW_MS = 2000
/** Full-frame detection slower than this on average (15 fps worth) switches to crops. */
export const SLOW_DETECT_MS = 1000 / 15
/** A full-frame probe faster than this on average (20 fps worth) returns to the full frame. */
export const FAST_DETECT_MS = 1000 / 20
/** How long crop mode holds before the first full-frame probe; doubled after each failed probe. */
export const CROP_HOLD_MS = 4000
/** The longest hold between probes. */
export const CROP_HOLD_MAX_MS = 60000
/** Detects failing in a row (after the first frame) that switch GPU to CPU, or end CPU tracking. */
export const DETECT_FAILURES_TO_SWITCH = 3
/** A pose wrist is cropped around only when the pose is at least this sure it is visible. */
export const WRIST_VISIBLE = 0.5
/** Crop side, at least: this many shoulder widths... */
export const HAND_CROP_SHOULDERS = 1.2
/** ...this many wrist-to-index lengths... */
export const HAND_CROP_REACH = 4
/** ...and this fraction of the video height. */
export const HAND_CROP_MIN = 0.25
/** Each crop tile's side on the canvas the hand landmarker sees, in pixels. */
export const CROP_TILE_PX = 256
/** Two hands from overlapping crops are one when wrist and middle-finger base are both closer
 *  than this fraction of the palm (wrist to middle-finger base), or than SAME_HAND_MIN. */
const SAME_HAND_PALMS = 0.5
const SAME_HAND_MIN = 0.03

export interface Point {
  x: number
  y: number
  z?: number
  visibility?: number
}

/** One frame's detection before mirroring: normalized image coordinates. */
export interface RawBody {
  pose: Point[] | null
  world: Point[] | null
  hands: TrackerHand[]
}

export interface PoseLandmarkerLike {
  detectForVideo(src: TexImageSource, t: number): { landmarks: Point[][]; worldLandmarks: Point[][] }
  close(): void
}

export interface HandLandmarkerLike {
  detectForVideo(src: TexImageSource, t: number): { landmarks: Point[][]; handedness?: { categoryName: string }[][] }
  close(): void
}

/** Makes landmarkers; the page cache is keyed by this object. */
export interface LandmarkerFactory {
  pose: (delegate: Delegate) => Promise<PoseLandmarkerLike>
  hands: (delegate: Delegate) => Promise<HandLandmarkerLike>
}

/** A crop of the video, normalized: square in pixels, around the owner's `side` wrist. */
export interface CropRect {
  x: number
  y: number
  w: number
  h: number
  side: Side
}

/** Draws the rects side by side (one CROP_TILE_PX square each) and returns the image. */
export type Cropper = (video: HTMLVideoElement, rects: CropRect[]) => TexImageSource

export interface BodyTrackerDeps {
  factory?: LandmarkerFactory
  crop?: Cropper
  /** Wall clock in ms for timing detections (performance.now by default). */
  clock?: () => number
  /** Where a GPU fallback is reported (console.warn by default). */
  report?: (message: string) => void
}

/** A borrowed tracker before frame shaping; useCameraGestures shapes its frames itself. */
export interface RawBodyTracker {
  detect(video: HTMLVideoElement, t: number): RawBody | Promise<RawBody>
  readonly delegate: Delegate
  readonly handsAroundPose: boolean
  /** Average wall time of a detection over the last DETECT_WINDOW_MS (null before any). */
  readonly msPerFrame: number | null
  close(): void
}

/** The page's tracking is gone (both delegates failed): end the session, reload to try again. */
export class TrackingLost extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'TrackingLost'
  }
}

export interface BodyTracker {
  /** One inference on the current video frame; `t` is a ms timestamp. */
  detect(video: HTMLVideoElement, t: number): BodyFrame | Promise<BodyFrame>
  readonly delegate: Delegate
  readonly handsAroundPose: boolean
  readonly msPerFrame: number | null
  /** Ends this borrow; the page keeps its landmarkers. */
  close(): void
}

// ---- frame rate ---------------------------------------------------------------------------------

/** Frames per second over the last `windowMs`. Platform-free; the caller supplies time. */
export class RateMeter {
  private times: number[] = []
  private start: number | null = null
  readonly windowMs: number
  constructor(windowMs = FPS_WINDOW_MS) {
    this.windowMs = windowMs
  }

  push(t: number): void {
    const last = this.times[this.times.length - 1]
    if (last !== undefined && t - last > this.windowMs) this.reset() // a stall, not a slow tracker
    if (this.start === null) this.start = t
    this.times.push(t)
    this.drop(t)
  }

  /** The rate over the last window, once a whole window has been seen; null before. */
  rate(t: number): number | null {
    if (this.start === null || t - this.start < this.windowMs) return null
    this.drop(t)
    return this.times.length / (this.windowMs / 1000)
  }

  reset(): void {
    this.times = []
    this.start = null
  }

  private drop(t: number) {
    while (this.times.length && this.times[0] <= t - this.windowMs) this.times.shift()
  }
}

/** The mean of timed samples over the last `windowMs`. Platform-free. */
export class TimeAverage {
  private samples: { t: number; v: number }[] = []
  private start: number | null = null
  readonly windowMs: number
  constructor(windowMs = DETECT_WINDOW_MS) {
    this.windowMs = windowMs
  }

  push(t: number, v: number): void {
    if (this.start === null) this.start = t
    this.samples.push({ t, v })
    while (this.samples.length && this.samples[0].t <= t - this.windowMs) this.samples.shift()
  }

  /** The mean of the samples in the window (null when there are none). */
  mean(): number | null {
    if (!this.samples.length) return null
    return this.samples.reduce((a, s) => a + s.v, 0) / this.samples.length
  }

  /** True once samples span a whole window. */
  full(t: number): boolean {
    return this.start !== null && t - this.start >= this.windowMs
  }

  reset(): void {
    this.samples = []
    this.start = null
  }
}

// ---- frame shaping ------------------------------------------------------------------------------

const SPAN = 1 - 2 * CAMERA_MARGIN
const mx = (x: number) => (1 - x - CAMERA_MARGIN) / SPAN
const my = (y: number) => (y - CAMERA_MARGIN) / SPAN

function poseArray(p: Point[]): Float32Array {
  const out = new Float32Array(POSE_LEN)
  for (let i = 0; i < POSE_POINTS; i++) {
    out[i * 4] = mx(p[i].x)
    out[i * 4 + 1] = my(p[i].y)
    out[i * 4 + 2] = (p[i].z ?? 0) / SPAN
    out[i * 4 + 3] = p[i].visibility ?? 0
  }
  return out
}

function worldArray(p: Point[]): Float32Array {
  const out = new Float32Array(WORLD_LEN)
  for (let i = 0; i < POSE_POINTS; i++) {
    out[i * 3] = -p[i].x
    out[i * 3 + 1] = p[i].y
    out[i * 3 + 2] = p[i].z ?? 0
  }
  return out
}

function handArray(lm: TrackerHand['landmarks']): Float32Array {
  const out = new Float32Array(HAND_LEN)
  for (let i = 0; i < 21; i++) {
    out[i * 3] = mx(lm[i].x)
    out[i * 3 + 1] = my(lm[i].y)
    out[i * 3 + 2] = (lm[i].z ?? 0) / SPAN
  }
  return out
}

export const emptyBodyFrame = (t: number, aspect = 4 / 3): BodyFrame => ({ t, pose: null, world: null, hands: [], aspect })

/**
 * Shapes raw detections into a BodyFrame and the #48 TrackedFrame, with the same hand ids in both
 * (measureHand pointer, assignHandIds). reset() forgets the previous hands (tracking lost).
 */
export function createFrameBuilder() {
  let prev: { id: string; x: number; y: number }[] = []
  let ids = 0
  return {
    build(t: number, raw: RawBody, aspect: number): { body: BodyFrame; tracked: TrackedFrame } {
      const measured = raw.hands.flatMap((hand) => {
        if (hand.landmarks.length < 21) return []
        const m = measureHand(hand, aspect)
        return m ? [{ ...m, hand }] : []
      })
      const assigned = assignHandIds(prev, measured, () => `h${++ids}`)
      prev = assigned.map(({ id, x, y }) => ({ id, x, y }))
      const pose = raw.pose && raw.pose.length >= POSE_POINTS ? raw.pose : null
      const world = pose && raw.world && raw.world.length >= POSE_POINTS ? raw.world : null
      return {
        tracked: { t, hands: assigned.map(({ id, x, y, pinch }) => ({ id, x, y, pinch })) },
        body: {
          t,
          pose: pose ? poseArray(pose) : null,
          world: world ? worldArray(world) : null,
          hands: assigned.map((a) => ({
            id: a.id,
            side: a.hand.side ?? (a.x >= 0.5 ? 'right' : 'left'),
            pts: handArray(a.hand.landmarks),
          })),
          aspect,
        },
      }
    },
    reset() {
      prev = []
    },
  }
}

// ---- sides and crops ----------------------------------------------------------------------------

const visible = (p: Point | undefined) => !!p && (p.visibility ?? 1) >= WRIST_VISIBLE

/** Gives hands the side of the nearer visible pose wrist (best pairing of the two). */
export function sidesFromPose(pose: Point[], hands: TrackerHand[], aspect: number): TrackerHand[] {
  const wrists = (
    [
      ['left', pose[POSE_ID.leftWrist]],
      ['right', pose[POSE_ID.rightWrist]],
    ] as const
  ).filter(([, p]) => visible(p))
  if (!wrists.length || !hands.length) return hands
  const d = (h: TrackerHand, p: Point) => Math.hypot((h.landmarks[0].x - p.x) * aspect, h.landmarks[0].y - p.y)
  const pairs: { i: number; side: Side; d: number }[] = []
  hands.forEach((h, i) => wrists.forEach(([side, p]) => pairs.push({ i, side, d: d(h, p) })))
  pairs.sort((a, b) => a.d - b.d)
  const sides: (Side | undefined)[] = hands.map(() => undefined)
  const taken = new Set<Side>()
  for (const { i, side } of pairs) {
    if (sides[i] || taken.has(side)) continue
    sides[i] = side
    taken.add(side)
  }
  // A hand no visible wrist claimed keeps its own side unless a paired hand has it: then the other.
  hands.forEach((h, i) => {
    if (sides[i] || !h.side) return
    const other: Side = h.side === 'left' ? 'right' : 'left'
    sides[i] = !taken.has(h.side) ? h.side : !taken.has(other) ? other : h.side
    taken.add(sides[i]!)
  })
  return hands.map((h, i) => (sides[i] ? { ...h, side: sides[i] } : h))
}

/** One square crop (in pixels) per visible pose wrist, around the hand, kept inside the frame. */
export function wristRects(pose: Point[], width: number, height: number): CropRect[] {
  const ls = pose[POSE_ID.leftShoulder]
  const rs = pose[POSE_ID.rightShoulder]
  const shoulders = ls && rs ? Math.hypot((ls.x - rs.x) * width, (ls.y - rs.y) * height) : 0
  const out: CropRect[] = []
  for (const [side, wi, ii] of [
    ['left', POSE_ID.leftWrist, POSE_ID.leftIndex],
    ['right', POSE_ID.rightWrist, POSE_ID.rightIndex],
  ] as const) {
    const wrist = pose[wi]
    if (!visible(wrist)) continue
    const index = pose[ii] ?? wrist
    const reach = Math.hypot((index.x - wrist.x) * width, (index.y - wrist.y) * height)
    const s = Math.min(
      width,
      height,
      Math.max(HAND_CROP_SHOULDERS * shoulders, HAND_CROP_REACH * reach, HAND_CROP_MIN * height),
    )
    const w = s / width
    const h = s / height
    const cx = (wrist.x + index.x) / 2
    const cy = (wrist.y + index.y) / 2
    out.push({
      x: Math.min(1 - w, Math.max(0, cx - w / 2)),
      y: Math.min(1 - h, Math.max(0, cy - h / 2)),
      w,
      h,
      side,
    })
  }
  return out
}

const MIDDLE_MCP = 9
function sameHand(a: TrackerHand['landmarks'], b: TrackerHand['landmarks']): boolean {
  const d = (p: Point, q: Point) => Math.hypot(p.x - q.x, p.y - q.y)
  if (a.length <= MIDDLE_MCP || b.length <= MIDDLE_MCP) return d(a[0], b[0]) < SAME_HAND_MIN
  const near = Math.max(SAME_HAND_MIN, SAME_HAND_PALMS * Math.min(d(a[0], a[MIDDLE_MCP]), d(b[0], b[MIDDLE_MCP])))
  return d(a[0], b[0]) < near && d(a[MIDDLE_MCP], b[MIDDLE_MCP]) < near
}

/** Maps hands found on the side-by-side crop back into full-frame image coordinates. */
export function handsFromCrop(found: Point[][], rects: CropRect[]): TrackerHand[] {
  const n = rects.length
  const out: TrackerHand[] = []
  for (const lm of found) {
    if (!lm.length) continue
    const i = Math.min(n - 1, Math.max(0, Math.floor(lm[0].x * n)))
    const r = rects[i]
    const landmarks = lm.map((p) => ({ x: r.x + (p.x * n - i) * r.w, y: r.y + p.y * r.h, z: (p.z ?? 0) * n * r.w }))
    if (out.some((o) => sameHand(o.landmarks, landmarks))) continue // one hand seen in two crops
    out.push({ landmarks, side: r.side })
  }
  return out
}

/** The default cropper: one canvas reused, an OffscreenCanvas where the browser has one. */
export function canvasCropper(): Cropper {
  let canvas: OffscreenCanvas | HTMLCanvasElement | null = null
  let ctx: OffscreenCanvasRenderingContext2D | CanvasRenderingContext2D | null = null
  return (video, rects) => {
    const width = CROP_TILE_PX * Math.max(1, rects.length)
    if (!canvas) {
      if (typeof OffscreenCanvas === 'function') {
        const c = new OffscreenCanvas(width, CROP_TILE_PX)
        ctx = c.getContext('2d')
        canvas = c
      } else {
        const c = document.createElement('canvas')
        c.width = width
        c.height = CROP_TILE_PX
        ctx = c.getContext('2d')
        canvas = c
      }
    }
    if (canvas.width !== width) canvas.width = width
    if (!ctx) throw new Error('no 2D canvas for the hand crop')
    ctx.clearRect(0, 0, width, CROP_TILE_PX)
    const W = video.videoWidth
    const H = video.videoHeight
    rects.forEach((r, i) =>
      ctx!.drawImage(video, r.x * W, r.y * H, r.w * W, r.h * H, i * CROP_TILE_PX, 0, CROP_TILE_PX, CROP_TILE_PX),
    )
    return canvas
  }
}

// ---- the page's landmarkers ---------------------------------------------------------------------

const safeClose = (m: { close(): void } | null | undefined) => {
  try {
    m?.close()
  } catch {
    // a landmarker that failed half way may throw on close: it is gone either way
  }
}

const reason = (e: unknown) => (e instanceof Error ? e.message : String(e))

async function createPair(f: LandmarkerFactory, delegate: Delegate) {
  const pose = await f.pose(delegate)
  try {
    return { pose, hands: await f.hands(delegate) }
  } catch (e) {
    safeClose(pose) // never two of a kind: this one goes before any retry
    throw e
  }
}

/** The page's one pose and one hand landmarker, and the delegate they run on. */
export class PageLandmarkers {
  /** True once a GPU frame went through both landmarkers (no first-detect fallback after). */
  verified = false
  private poseT = -Infinity
  private handsT = -Infinity
  private switching: Promise<void> | null = null
  /** Detects failed in a row since the last good one. */
  failures = 0
  /** Both delegates failed: nothing tracks on this page until it reloads. */
  dead = false

  delegate: Delegate
  private readonly factory: LandmarkerFactory
  private pair: { pose: PoseLandmarkerLike; hands: HandLandmarkerLike } | null
  private readonly report: (m: string) => void

  constructor(
    factory: LandmarkerFactory,
    delegate: Delegate,
    pair: { pose: PoseLandmarkerLike; hands: HandLandmarkerLike },
    report: (m: string) => void,
  ) {
    this.factory = factory
    this.delegate = delegate
    this.pair = pair
    this.report = report
    if (delegate === 'CPU') this.verified = true
  }

  /** Resolves when a GPU-to-CPU switch in progress is done (null when none is). */
  get pending(): Promise<void> | null {
    return this.switching
  }

  pose(src: TexImageSource, t: number) {
    if (!this.pair) throw new Error('body tracking is not loaded')
    this.poseT = Math.max(t, this.poseT + 1)
    return this.pair.pose.detectForVideo(src, this.poseT)
  }

  hands(src: TexImageSource, t: number) {
    if (!this.pair) throw new Error('body tracking is not loaded')
    this.handsT = Math.max(t, this.handsT + 1)
    return this.pair.hands.detectForVideo(src, this.handsT)
  }

  /** GPU detection failed: free both GPU landmarkers, then make the CPU ones (once per page).
   *  Rejects with TrackingLost when the CPU ones cannot be made. */
  toCpu(e: unknown): Promise<void> {
    if (this.switching) return this.switching
    this.report(`gestures: GPU tracking failed (${reason(e)}); using the CPU`)
    this.switching = (async () => {
      this.release()
      this.failures = 0
      try {
        this.pair = await createPair(this.factory, 'CPU')
      } catch (err) {
        this.die(err)
        throw new TrackingLost(`body tracking could not start on the CPU: ${reason(err)}`)
      }
      this.delegate = 'CPU'
      this.verified = true
    })().finally(() => {
      this.switching = null
    })
    return this.switching
  }

  /** Ends this page's tracking: frees the landmarkers; borrowing again throws until reload. */
  die(e: unknown): void {
    this.release()
    this.dead = true
    this.verified = true
    this.report(`gestures: body tracking stopped (${reason(e)}); reload the page to try again`)
  }

  private release() {
    const old = this.pair
    this.pair = null
    safeClose(old?.pose)
    safeClose(old?.hands)
    this.poseT = this.handsT = -Infinity
  }
}

let defaultFactory: LandmarkerFactory | null = null
/** MediaPipe from this origin: the WASM files once, then a landmarker of each kind on request. */
function mediapipeFactory(): LandmarkerFactory {
  if (defaultFactory) return defaultFactory
  let fileset: Promise<unknown> | null = null
  const files = async () => {
    const { FilesetResolver } = await import('@mediapipe/tasks-vision')
    fileset ??= FilesetResolver.forVisionTasks(WASM_URL).catch((e: unknown) => {
      fileset = null
      throw e
    })
    return fileset as ReturnType<typeof FilesetResolver.forVisionTasks>
  }
  defaultFactory = {
    pose: async (delegate) => {
      const { PoseLandmarker } = await import('@mediapipe/tasks-vision')
      return PoseLandmarker.createFromOptions(await files(), {
        baseOptions: { modelAssetPath: POSE_MODEL_URL, delegate },
        runningMode: 'VIDEO',
        numPoses: 1,
      })
    },
    hands: async (delegate) => {
      const { HandLandmarker } = await import('@mediapipe/tasks-vision')
      return HandLandmarker.createFromOptions(await files(), {
        baseOptions: { modelAssetPath: HAND_MODEL_URL, delegate },
        runningMode: 'VIDEO',
        numHands: 2,
      })
    },
  }
  return defaultFactory
}

export const HAND_MODEL_URL = '/assets/gestures/hand_landmarker.task'
export const POSE_MODEL_URL = '/assets/gestures/pose_landmarker_full.task'
export const WASM_URL = '/assets/gestures/wasm'

const pages = new WeakMap<LandmarkerFactory, Promise<PageLandmarkers>>()

/**
 * The page's landmarkers, made on the first call (GPU first when asked, CPU if the GPU cannot
 * make them) and shared after; a later call's delegate is ignored.
 */
export function loadBodyRuntime(delegate: Delegate = 'GPU', deps: BodyTrackerDeps = {}): Promise<PageLandmarkers> {
  const factory = deps.factory ?? mediapipeFactory()
  const report = deps.report ?? ((m: string) => console.warn(m))
  const existing = pages.get(factory)
  if (existing) return existing
  const forget = () => {
    if (pages.get(factory) === loading) pages.delete(factory)
  }
  const loading: Promise<PageLandmarkers> = (async () => {
    if (delegate === 'GPU') {
      try {
        return new PageLandmarkers(factory, 'GPU', await createPair(factory, 'GPU'), report)
      } catch (e) {
        report(`gestures: GPU tracking could not start (${reason(e)}); using the CPU`)
      }
    }
    return new PageLandmarkers(factory, 'CPU', await createPair(factory, 'CPU'), report)
  })()
  loading.catch(forget)
  pages.set(factory, loading)
  return loading
}

// ---- borrowing ----------------------------------------------------------------------------------

const EMPTY_RAW: RawBody = { pose: null, world: null, hands: [] }
const sizeOf = (video: HTMLVideoElement) => ({ W: video.videoWidth || 640, H: video.videoHeight || 480 })

/** A session's tracker on the page's landmarkers, with its own timing and crop mode. Throws
 *  TrackingLost when the page's tracking is dead. */
export function borrowBodyTracker(page: PageLandmarkers, deps: BodyTrackerDeps = {}): RawBodyTracker {
  if (page.dead) throw new TrackingLost('body tracking stopped on this page: reload it to try again')
  const crop = deps.crop ?? canvasCropper()
  const clock = deps.clock ?? (() => performance.now())
  /** Full-frame detection time, for the mode decision (restarted at each mode change). */
  const fullTime = new TimeAverage()
  /** Every detection's time, for the chip. */
  const allTime = new TimeAverage()
  let mode: 'full' | 'crop' | 'probe' = 'full'
  let hold = CROP_HOLD_MS
  let holdUntil = 0
  let closed = false

  /** Decides the next frame's mode from this frame's time `ms` (mode it ran in: `ran`). */
  const step = (t: number, ms: number, ran: 'full' | 'crop') => {
    allTime.push(t, ms)
    if (mode === 'crop') {
      if (t >= holdUntil) {
        mode = 'probe'
        fullTime.reset()
      }
      return
    }
    if (ran !== 'full') return // no pose this frame: it did not run the crop
    fullTime.push(t, ms)
    if (!fullTime.full(t)) return
    const mean = fullTime.mean() ?? 0
    if (mode === 'full' && mean > SLOW_DETECT_MS) {
      mode = 'crop'
      holdUntil = t + hold
    } else if (mode === 'probe') {
      if (mean < FAST_DETECT_MS) {
        mode = 'full'
        hold = CROP_HOLD_MS
      } else {
        hold = Math.min(CROP_HOLD_MAX_MS, hold * 2)
        mode = 'crop'
        holdUntil = t + hold
      }
      fullTime.reset()
    }
  }

  const once = (video: HTMLVideoElement, t: number): RawBody => {
    const started = clock()
    const { W, H } = sizeOf(video)
    const pr = page.pose(video, t)
    const pose = pr.landmarks[0] ?? null
    const world = pose ? (pr.worldLandmarks[0] ?? null) : null
    let hands: TrackerHand[]
    let ran: 'full' | 'crop' = 'full'
    if (mode === 'crop' && pose) {
      ran = 'crop'
      const rects = wristRects(pose, W, H)
      hands = rects.length ? handsFromCrop(page.hands(crop(video, rects), t).landmarks, rects) : []
    } else {
      const hr = page.hands(video, t)
      hands = hr.landmarks.map((landmarks, i) => {
        const label = hr.handedness?.[i]?.[0]?.categoryName
        // MediaPipe labels a mirrored (selfie) image; this video is not mirrored: swap.
        const side: Side | undefined = label === 'Left' ? 'right' : label === 'Right' ? 'left' : undefined
        return { landmarks, side }
      })
      page.verified = true
    }
    // The same pose-based sides in both modes; a crop's (or handedness) side only as fallback.
    if (pose) hands = sidesFromPose(pose, hands, W / H)
    page.failures = 0
    step(t, clock() - started, ran)
    return { pose, world, hands }
  }

  const detect = (video: HTMLVideoElement, t: number): RawBody | Promise<RawBody> => {
    if (closed) return EMPTY_RAW
    if (page.dead) throw new TrackingLost('body tracking stopped on this page')
    const pending = page.pending
    if (pending) return pending.then(() => detect(video, t))
    const firstGpu = page.delegate === 'GPU' && !page.verified
    try {
      return once(video, t)
    } catch (e) {
      if (firstGpu) return page.toCpu(e).then(() => (closed ? EMPTY_RAW : detect(video, t)))
      page.failures++
      if (page.failures < DETECT_FAILURES_TO_SWITCH) throw e // one bad frame
      if (page.delegate === 'GPU') return page.toCpu(e).then(() => (closed ? EMPTY_RAW : detect(video, t)))
      page.die(e)
      throw new TrackingLost(`body tracking failed on the CPU too: ${reason(e)}`)
    }
  }

  return {
    detect,
    get delegate() {
      return page.delegate
    },
    get handsAroundPose() {
      return mode === 'crop'
    },
    get msPerFrame() {
      return allTime.mean()
    },
    close: () => {
      closed = true
    },
  }
}

/**
 * A body tracker for one session (the recorder, tests): borrows the page's landmarkers and shapes
 * BodyFrames. GPU first when asked; CPU if the GPU cannot make them or fails its first frame.
 */
export async function loadBodyTracker(opts: { delegate: Delegate }, deps: BodyTrackerDeps = {}): Promise<BodyTracker> {
  const raw = borrowBodyTracker(await loadBodyRuntime(opts.delegate, deps), deps)
  const builder = createFrameBuilder()
  const shape = (video: HTMLVideoElement, t: number, r: RawBody) => {
    const { W, H } = sizeOf(video)
    return builder.build(t, r, W / H).body
  }
  return {
    detect(video, t) {
      const r = raw.detect(video, t)
      return r instanceof Promise ? r.then((x) => shape(video, t, x)) : shape(video, t, r)
    },
    get delegate() {
      return raw.delegate
    },
    get handsAroundPose() {
      return raw.handsAroundPose
    },
    get msPerFrame() {
      return raw.msPerFrame
    },
    close: () => raw.close(),
  }
}
