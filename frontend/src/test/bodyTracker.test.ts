import { describe, expect, it, vi } from 'vitest'
import {
  CROP_HOLD_MAX_MS,
  CROP_HOLD_MS,
  DETECT_FAILURES_TO_SWITCH,
  DETECT_WINDOW_MS,
  FAST_DETECT_MS,
  loadBodyTracker,
  SLOW_DETECT_MS,
  TrackingLost,
  wristRects,
  type BodyTracker,
  type CropRect,
  type Cropper,
  type Delegate,
  type HandLandmarkerLike,
  type LandmarkerFactory,
  type Point,
  type PoseLandmarkerLike,
} from '../moves/bodyTracker'

// ---- fakes ---------------------------------------------------------------------------------------

const video = { videoWidth: 640, videoHeight: 480 } as HTMLVideoElement
const M = 0.1
const span = 1 - 2 * M
const mirrorX = (x: number) => (1 - x - M) / span
const mapY = (y: number) => (y - M) / span

/** A standing pose, unmirrored image coordinates: the owner's left wrist is on the image's right. */
function posePoints(): Point[] {
  const p: Point[] = Array.from({ length: 33 }, (_, i) => ({ x: 0.5, y: 0.5, z: -0.1 * (i % 3), visibility: 0.9 }))
  p[11] = { x: 0.6, y: 0.4, z: 0, visibility: 0.99 } // left shoulder
  p[12] = { x: 0.4, y: 0.4, z: 0, visibility: 0.99 } // right shoulder
  p[15] = { x: 0.7, y: 0.6, z: -0.2, visibility: 0.95 } // left wrist
  p[16] = { x: 0.3, y: 0.6, z: -0.2, visibility: 0.95 } // right wrist
  p[19] = { x: 0.7, y: 0.55, z: -0.2, visibility: 0.9 } // left index
  p[20] = { x: 0.3, y: 0.55, z: -0.2, visibility: 0.9 } // right index
  return p
}
const worldPoints = (): Point[] => Array.from({ length: 33 }, (_, i) => ({ x: 0.01 * i, y: -0.02 * i, z: 0.03 }))

/** A hand whose thumb and index tips meet at (x, y) in the image the landmarker was given. */
function handPoints(x: number, y: number, size = 0.1): Point[] {
  const lm = Array.from({ length: 21 }, (_, i) => ({ x, y, z: -0.01 * i }))
  lm[0] = { x, y: y + size, z: 0 } // wrist
  lm[9] = { x, y, z: -0.02 }
  lm[4] = { x: x - size / 2, y, z: -0.03 }
  lm[8] = { x: x + size / 2, y, z: -0.04 }
  return lm
}

interface Fakes {
  factory: LandmarkerFactory & { pose: ReturnType<typeof vi.fn>; hands: ReturnType<typeof vi.fn> }
  poses: (PoseLandmarkerLike & { delegate: Delegate; closed: boolean; detectForVideo: ReturnType<typeof vi.fn> })[]
  handers: (HandLandmarkerLike & { delegate: Delegate; closed: boolean; detectForVideo: ReturnType<typeof vi.fn> })[]
  /** Most alive at once, per kind. */
  peak: { pose: number; hands: number }
  handsOut: { landmarks: Point[][]; handedness?: { categoryName: string }[][] }
  pose: Point[] | null
  /** The wall clock the tracker times detections with. */
  now: number
  /** What each detect costs on the clock, in ms: pose, full-frame hands, hands on a crop. */
  cost: { pose: number; hands: number; crop: number }
  /** Pose detects on these delegates throw (a lost GL context, say). */
  failing: Set<Delegate>
  /** Creation on these delegates throws, per kind (can change during a test). */
  failCreate: Partial<Record<'pose' | 'hands', Delegate[]>>
  clock: () => number
}

function fakes(opts: { failCreate?: Partial<Record<'pose' | 'hands', Delegate[]>>; failFirstDetect?: Delegate } = {}): Fakes {
  const f = {
    poses: [],
    handers: [],
    peak: { pose: 0, hands: 0 },
    handsOut: { landmarks: [] },
    pose: posePoints(),
    now: 0,
    cost: { pose: 2, hands: 2, crop: 1 },
    failing: new Set<Delegate>(),
    failCreate: { ...opts.failCreate },
  } as unknown as Fakes
  f.clock = () => f.now
  const alive = (k: 'pose' | 'hands') => (k === 'pose' ? f.poses : f.handers).filter((x) => !x.closed).length
  const bump = (k: 'pose' | 'hands') => (f.peak[k] = Math.max(f.peak[k], alive(k)))
  f.factory = {
    pose: vi.fn(async (delegate: Delegate) => {
      if (f.failCreate.pose?.includes(delegate)) throw new Error(`no ${delegate} for pose`)
      let first = true
      const m = {
        delegate,
        closed: false,
        detectForVideo: vi.fn((_src: TexImageSource, _t: number) => {
          if (first && opts.failFirstDetect === delegate) {
            first = false
            throw new Error('WebGL: INVALID_OPERATION')
          }
          first = false
          if (f.failing.has(delegate)) throw new Error('WebGL: CONTEXT_LOST_WEBGL')
          f.now += f.cost.pose
          return { landmarks: f.pose ? [f.pose] : [], worldLandmarks: f.pose ? [worldPoints()] : [] }
        }),
        close: () => void (m.closed = true),
      }
      f.poses.push(m)
      bump('pose')
      return m
    }),
    hands: vi.fn(async (delegate: Delegate) => {
      if (f.failCreate.hands?.includes(delegate)) throw new Error(`no ${delegate} for hands`)
      const m = {
        delegate,
        closed: false,
        detectForVideo: vi.fn((src: TexImageSource, _t: number) => {
          f.now += src === video ? f.cost.hands : f.cost.crop
          return f.handsOut
        }),
        close: () => void (m.closed = true),
      }
      f.handers.push(m)
      bump('hands')
      return m
    }),
  }
  return f
}

const report = () => vi.fn<(m: string) => void>()

// ---- tests ---------------------------------------------------------------------------------------

describe('loadBodyTracker', () => {
  it('test_gpu_is_tried_first_and_cpu_follows_a_gpu_failure', async () => {
    // GPU works: GPU only.
    const ok = fakes()
    const t1 = await loadBodyTracker({ delegate: 'GPU' }, { factory: ok.factory, report: report() })
    expect(t1.delegate).toBe('GPU')
    expect(ok.factory.pose.mock.calls).toEqual([['GPU']])
    expect(ok.factory.hands.mock.calls).toEqual([['GPU']])

    // GPU creation throws (hands, after pose made it): CPU, reported, and still tracking.
    const bad = fakes({ failCreate: { hands: ['GPU'] } })
    const said = report()
    const t2 = await loadBodyTracker({ delegate: 'GPU' }, { factory: bad.factory, report: said })
    expect(t2.delegate).toBe('CPU')
    expect(bad.factory.pose.mock.calls).toEqual([['GPU'], ['CPU']])
    expect(bad.factory.hands.mock.calls).toEqual([['GPU'], ['CPU']])
    expect(said).toHaveBeenCalledWith(expect.stringMatching(/GPU[\s\S]*CPU/))
    expect(bad.poses[0].closed).toBe(true) // the GPU pose was freed before the CPU one was made
    expect(bad.peak).toEqual({ pose: 1, hands: 1 })
    const f2 = await t2.detect(video, 10)
    expect(f2.pose).not.toBeNull()

    // The first GPU detect throws a GL error: recreated on the CPU, that frame still tracked.
    const gl = fakes({ failFirstDetect: 'GPU' })
    const said3 = report()
    const t3 = await loadBodyTracker({ delegate: 'GPU' }, { factory: gl.factory, report: said3 })
    expect(t3.delegate).toBe('GPU')
    const f3 = await t3.detect(video, 10)
    expect(t3.delegate).toBe('CPU')
    expect(f3.pose).not.toBeNull()
    expect(said3).toHaveBeenCalledWith(expect.stringMatching(/GPU[\s\S]*CPU/))
    expect(gl.poses.map((p) => [p.delegate, p.closed])).toEqual([
      ['GPU', true],
      ['CPU', false],
    ])
    expect(gl.handers.map((p) => [p.delegate, p.closed])).toEqual([
      ['GPU', true],
      ['CPU', false],
    ])
    expect(gl.peak).toEqual({ pose: 1, hands: 1 })
    // A later detect is a plain CPU frame (no second fallback).
    expect((await t3.detect(video, 50)).pose).not.toBeNull()
    expect(gl.factory.pose).toHaveBeenCalledTimes(2)

    // Both delegates failing is a failed load.
    const none = fakes({ failCreate: { pose: ['GPU', 'CPU'] } })
    await expect(loadBodyTracker({ delegate: 'GPU' }, { factory: none.factory, report: report() })).rejects.toThrow()
  })

  it('test_one_pose_and_one_hand_landmarker_per_page', async () => {
    const f = fakes()
    const deps = { factory: f.factory, report: report() }
    const [a, b] = await Promise.all([loadBodyTracker({ delegate: 'GPU' }, deps), loadBodyTracker({ delegate: 'GPU' }, deps)])
    a.close()
    const c = await loadBodyTracker({ delegate: 'GPU' }, deps)
    b.close()
    c.close()
    expect(f.factory.pose).toHaveBeenCalledTimes(1)
    expect(f.factory.hands).toHaveBeenCalledTimes(1)
    // A session's close() only ends the borrow: the page keeps its landmarkers.
    expect(f.poses[0].closed).toBe(false)
    expect(f.handers[0].closed).toBe(false)
    // Timestamps handed to a landmarker keep increasing across borrowers.
    const d = await loadBodyTracker({ delegate: 'GPU' }, deps)
    await d.detect(video, 100)
    const e = await loadBodyTracker({ delegate: 'GPU' }, deps)
    await e.detect(video, 100)
    const ts = f.poses[0].detectForVideo.mock.calls.map((c) => c[1] as number)
    expect(ts[1]).toBeGreaterThan(ts[0])
    // A failed load is forgotten and tried again.
    const g = fakes({ failCreate: { pose: ['GPU', 'CPU'] } })
    const gd = { factory: g.factory, report: report() }
    await expect(loadBodyTracker({ delegate: 'GPU' }, gd)).rejects.toThrow()
    await expect(loadBodyTracker({ delegate: 'GPU' }, gd)).rejects.toThrow()
    expect(g.factory.pose).toHaveBeenCalledTimes(4)
  })

  it('test_frames_are_mirrored_once_and_hands_keep_ids_by_position', async () => {
    const f = fakes()
    const tr = await loadBodyTracker({ delegate: 'GPU' }, { factory: f.factory, report: report() })
    // Image right = the owner's left (near the pose's left wrist); image left = the owner's right.
    const onLeft = handPoints(0.7, 0.55)
    const onRight = handPoints(0.3, 0.55)
    f.handsOut = { landmarks: [onLeft, onRight], handedness: [[{ categoryName: 'Left' }], [{ categoryName: 'Right' }]] }
    const a = await tr.detect(video, 1000)
    expect(a.t).toBe(1000)
    expect(f.poses[0].detectForVideo).toHaveBeenCalledWith(video, 1000)

    // Pose: 33×[x,y,z,visibility], mirrored once, 0..1 of the usable area.
    expect(a.pose).toBeInstanceOf(Float32Array)
    expect(a.pose!.length).toBe(132)
    expect(a.pose![15 * 4]).toBeCloseTo(mirrorX(0.7)) // left wrist lands on the mirrored right
    expect(a.pose![15 * 4 + 1]).toBeCloseTo(mapY(0.6))
    expect(a.pose![15 * 4 + 2]).toBeCloseTo(-0.2 / span)
    expect(a.pose![15 * 4 + 3]).toBeCloseTo(0.95)
    expect(a.pose![15 * 4]).toBeLessThan(0.5) // as in a mirror: the owner's left hand on the screen's left
    // World: 33×[x,y,z] metres, hip-centred, x mirrored the same way.
    expect(a.world).toBeInstanceOf(Float32Array)
    expect(a.world!.length).toBe(99)
    expect(a.world![10 * 3]).toBeCloseTo(-0.1)
    expect(a.world![10 * 3 + 1]).toBeCloseTo(-0.2)
    expect(a.world![10 * 3 + 2]).toBeCloseTo(0.03)

    // Hands: 21×[x,y,z], mirrored once; side is the owner's hand.
    expect(a.hands).toHaveLength(2)
    const left = a.hands.find((h) => h.side === 'left')!
    const right = a.hands.find((h) => h.side === 'right')!
    expect(left.pts).toBeInstanceOf(Float32Array)
    expect(left.pts.length).toBe(63)
    expect(left.pts[0]).toBeCloseTo(mirrorX(0.7)) // wrist
    expect(left.pts[1]).toBeCloseTo(mapY(0.65))
    expect(left.pts[8 * 3]).toBeCloseTo(mirrorX(0.75)) // index tip: image right of the thumb, mirrored left of it
    expect(left.pts[8 * 3]).toBeLessThan(left.pts[4 * 3])
    expect(right.pts[0]).toBeCloseTo(mirrorX(0.3))
    expect(left.id).not.toBe(right.id)

    // The result order swaps and handedness is wrong: ids and sides follow position.
    f.handsOut = {
      landmarks: [handPoints(0.31, 0.55), handPoints(0.69, 0.55)],
      handedness: [[{ categoryName: 'Right' }], [{ categoryName: 'Right' }]],
    }
    const b = await tr.detect(video, 1033)
    expect(b.hands.map((h) => [h.id, h.side])).toEqual([
      [right.id, 'right'],
      [left.id, 'left'],
    ])

    // No pose: no pose arrays, and sides come from the (selfie-assuming, so swapped) handedness.
    f.pose = null
    f.handsOut = { landmarks: [handPoints(0.69, 0.55)], handedness: [[{ categoryName: 'Right' }]] }
    const c = await tr.detect(video, 1066)
    expect(c.pose).toBeNull()
    expect(c.world).toBeNull()
    expect(c.hands.map((h) => [h.id, h.side])).toEqual([[left.id, 'left']])
  })


  it('test_gpu_failing_after_its_first_frame_switches_to_the_cpu_and_then_ends', async () => {
    expect(DETECT_FAILURES_TO_SWITCH).toBe(3)
    const f = fakes()
    const said = report()
    const deps = { factory: f.factory, report: said, clock: f.clock }
    const tr = await loadBodyTracker({ delegate: 'GPU' }, deps)
    await tr.detect(video, 0) // verified on the GPU
    f.failing.add('GPU')
    // Two bad frames are just bad frames...
    expect(() => tr.detect(video, 33)).toThrow()
    expect(() => tr.detect(video, 66)).toThrow()
    expect(tr.delegate).toBe('GPU')
    // ...the third switches, close first, and that frame is tracked on the CPU.
    const f3 = await tr.detect(video, 100)
    expect(tr.delegate).toBe('CPU')
    expect(f3.pose).not.toBeNull()
    expect(said).toHaveBeenCalledWith(expect.stringMatching(/GPU[\s\S]*CPU/))
    expect(f.poses.map((p) => [p.delegate, p.closed])).toEqual([
      ['GPU', true],
      ['CPU', false],
    ])
    expect(f.peak).toEqual({ pose: 1, hands: 1 })
    // The CPU failing three in a row ends tracking: TrackingLost, landmarkers freed.
    f.failing.add('CPU')
    expect(() => tr.detect(video, 133)).toThrow()
    expect(() => tr.detect(video, 166)).toThrow()
    expect(() => tr.detect(video, 200)).toThrow(TrackingLost)
    expect(f.poses.every((p) => p.closed) && f.handers.every((h) => h.closed)).toBe(true)
    expect(() => tr.detect(video, 233)).toThrow(TrackingLost)
    // And the page lends no tracker until it reloads.
    await expect(loadBodyTracker({ delegate: 'GPU' }, deps)).rejects.toThrow(TrackingLost)
  })

  it('test_a_cpu_that_cannot_be_made_after_a_gpu_failure_ends_tracking', async () => {
    const f = fakes()
    const deps = { factory: f.factory, report: report(), clock: f.clock }
    const tr = await loadBodyTracker({ delegate: 'GPU' }, deps)
    await tr.detect(video, 0)
    f.failing.add('GPU')
    f.failCreate = { pose: ['CPU'] }
    expect(() => tr.detect(video, 33)).toThrow()
    expect(() => tr.detect(video, 66)).toThrow()
    await expect(tr.detect(video, 100)).rejects.toThrow(TrackingLost)
    expect(f.poses.filter((p) => !p.closed)).toEqual([])
    expect(f.handers.filter((h) => !h.closed)).toEqual([])
    await expect(loadBodyTracker({ delegate: 'GPU' }, deps)).rejects.toThrow(TrackingLost)
  })
})

/** Runs frames every `every` ms until `until`, noting the mode after each. */
async function run(tr: BodyTracker, from: number, until: number, every: number, modes: [number, boolean][]) {
  let t = from
  for (; t < until; t += every) {
    await tr.detect(video, t)
    modes.push([t, tr.handsAroundPose])
  }
  return t
}

/** How long each stretch of crop mode lasted. */
function cropStretches(modes: [number, boolean][]): number[] {
  const out: number[] = []
  let since: number | null = null
  for (const [t, on] of modes) {
    if (on && since === null) since = t
    if (!on && since !== null) {
      out.push(t - since)
      since = null
    }
  }
  return out
}

describe('hands around the pose', () => {
  it('names its constants', () => {
    expect(DETECT_WINDOW_MS).toBe(2000)
    expect(SLOW_DETECT_MS).toBeCloseTo(1000 / 15)
    expect(FAST_DETECT_MS).toBeCloseTo(1000 / 20)
    expect(CROP_HOLD_MS).toBe(4000)
    expect(CROP_HOLD_MAX_MS).toBe(60000)
  })

  it('test_a_slow_webcam_with_fast_detection_never_crops', async () => {
    const f = fakes()
    const crop = vi.fn<Cropper>(() => ({}) as TexImageSource)
    const tr = await loadBodyTracker({ delegate: 'GPU' }, { factory: f.factory, report: report(), crop, clock: f.clock })
    f.cost = { pose: 3, hands: 3, crop: 1 } // 6 ms a frame, at a 10 fps camera
    const modes: [number, boolean][] = []
    await run(tr, 0, 10000, 100, modes)
    expect(modes.some(([, on]) => on)).toBe(false)
    expect(crop).not.toHaveBeenCalled()
    expect(tr.msPerFrame).toBeCloseTo(6)
  })

  it('test_below_15_fps_hands_run_around_the_pose_wrists', async () => {
    const f = fakes()
    const tile = { tile: true } as unknown as TexImageSource
    const crop = vi.fn<Cropper>(() => tile)
    const tr = await loadBodyTracker({ delegate: 'GPU' }, { factory: f.factory, report: report(), crop, clock: f.clock })
    f.cost = { pose: 40, hands: 40, crop: 10 } // 80 ms on the full frame: under 15 fps
    f.handsOut = { landmarks: [handPoints(0.7, 0.55)] }
    const modes: [number, boolean][] = []
    let t = await run(tr, 0, 1900, 100, modes)
    expect(tr.handsAroundPose).toBe(false) // not a whole window yet
    t = await run(tr, t, 2100, 100, modes)
    expect(tr.handsAroundPose).toBe(true)
    expect(crop).not.toHaveBeenCalled()

    // The next frame runs the hand landmarker on a crop around both pose wrists.
    const hands = f.handers[0].detectForVideo
    hands.mockClear()
    // In the two-tile crop: a hand in the first tile (left wrist) and one in the second (right wrist).
    f.handsOut = { landmarks: [handPoints(0.25, 0.5, 0.2), handPoints(0.75, 0.5, 0.2)] }
    const fr = await tr.detect(video, (t += 100))
    expect(crop).toHaveBeenCalledTimes(1)
    const [src, rects] = crop.mock.calls[0]
    expect(src).toBe(video)
    expect(rects.map((r) => r.side)).toEqual(['left', 'right'])
    for (const [r, wx] of [
      [rects[0], 0.7],
      [rects[1], 0.3],
    ] as const) {
      expect(r.x).toBeLessThan(wx)
      expect(r.x + r.w).toBeGreaterThan(wx)
      expect(r.y).toBeLessThan(0.6)
      expect(r.y + r.h).toBeGreaterThan(0.6)
      expect(r.w * video.videoWidth).toBeCloseTo(r.h * video.videoHeight) // square in pixels
    }
    expect(hands).toHaveBeenCalledWith(tile, expect.any(Number))
    // Points map back into the full frame, then mirror once.
    expect(fr.hands.map((h) => h.side).sort()).toEqual(['left', 'right'])
    const l = fr.hands.find((h) => h.side === 'left')!
    const r0 = rects[0]
    expect(l.pts[0]).toBeCloseTo(mirrorX(r0.x + 0.5 * r0.w))
    expect(l.pts[1]).toBeCloseTo(mapY(r0.y + 0.7 * r0.h))

    // A wrist the pose cannot see gets no crop.
    f.pose![16] = { ...f.pose![16], visibility: 0.1 }
    await tr.detect(video, (t += 100))
    expect(crop.mock.calls[1][1].map((r) => r.side)).toEqual(['left'])
  })

  it('test_borderline_speed_backs_off_instead_of_flipping_every_4_s', async () => {
    const f = fakes()
    const crop = vi.fn<Cropper>(() => ({}) as TexImageSource)
    const tr = await loadBodyTracker({ delegate: 'GPU' }, { factory: f.factory, report: report(), crop, clock: f.clock })
    // The full frame is just too slow (70 ms), crops are quick: every probe fails.
    f.cost = { pose: 35, hands: 35, crop: 5 }
    const modes: [number, boolean][] = []
    await run(tr, 0, 70000, 100, modes)
    const stretches = cropStretches(modes)
    // Each crop stretch is its hold (4, 8, 16, 32 s) plus a 2 s full-frame probe between them.
    expect(stretches.length).toBeGreaterThanOrEqual(3)
    expect(stretches[0]).toBeGreaterThanOrEqual(CROP_HOLD_MS)
    expect(stretches[0]).toBeLessThan(CROP_HOLD_MS + 300)
    expect(stretches[1]).toBeGreaterThanOrEqual(2 * CROP_HOLD_MS)
    expect(stretches[1]).toBeLessThan(2 * CROP_HOLD_MS + 300)
    expect(stretches[2]).toBeGreaterThanOrEqual(4 * CROP_HOLD_MS)
    expect(stretches[2]).toBeLessThan(4 * CROP_HOLD_MS + 300)
    // Speed between the two thresholds on the full frame never crops at all.
    const g = fakes()
    const tg = await loadBodyTracker({ delegate: 'GPU' }, { factory: g.factory, report: report(), crop, clock: g.clock })
    g.cost = { pose: 30, hands: 30, crop: 5 } // 60 ms: under 66.7, over 50
    const gm: [number, boolean][] = []
    await run(tg, 0, 20000, 100, gm)
    expect(gm.some(([, on]) => on)).toBe(false)
  })

  it('test_a_probe_that_is_fast_again_returns_to_the_full_frame', async () => {
    const f = fakes()
    const crop = vi.fn<Cropper>(() => ({}) as TexImageSource)
    const tr = await loadBodyTracker({ delegate: 'GPU' }, { factory: f.factory, report: report(), crop, clock: f.clock })
    f.cost = { pose: 40, hands: 40, crop: 5 }
    const modes: [number, boolean][] = []
    let t = await run(tr, 0, 2500, 100, modes)
    expect(tr.handsAroundPose).toBe(true)
    f.cost = { pose: 10, hands: 10, crop: 5 } // 20 ms: well under 50
    t = await run(tr, t, 2500 + CROP_HOLD_MS + DETECT_WINDOW_MS + 500, 100, modes)
    expect(tr.handsAroundPose).toBe(false)
    const hands = f.handers[0].detectForVideo
    hands.mockClear()
    const after: [number, boolean][] = []
    await run(tr, t, t + 20000, 100, after)
    expect(after.some(([, on]) => on)).toBe(false)
    expect(hands).toHaveBeenCalledWith(video, expect.any(Number))
  })

  it('test_overlapping_crops_neither_double_a_hand_nor_give_both_the_same_side', async () => {
    const f = fakes()
    // Hands together in front of the chest: the two wrist crops overlap almost entirely.
    f.pose![15] = { x: 0.53, y: 0.6, z: 0, visibility: 0.95 }
    f.pose![16] = { x: 0.47, y: 0.6, z: 0, visibility: 0.95 }
    f.pose![19] = { x: 0.53, y: 0.55, z: 0, visibility: 0.9 }
    f.pose![20] = { x: 0.47, y: 0.55, z: 0, visibility: 0.9 }
    const rects = wristRects(f.pose!, 640, 480)
    expect(rects).toHaveLength(2)
    const overlap = Math.min(rects[0].x + rects[0].w, rects[1].x + rects[1].w) - Math.max(rects[0].x, rects[1].x)
    expect(overlap / rects[0].w).toBeGreaterThan(0.7)
    /** Where an image-frame hand appears on the side-by-side crop's tile `i`. */
    const onTile = (pts: Point[], i: number, r: CropRect): Point[] =>
      pts.map((p) => ({ x: (i + (p.x - r.x) / r.w) / 2, y: (p.y - r.y) / r.h, z: (p.z ?? 0) / (2 * r.w) }))
    const ownersLeft = handPoints(0.54, 0.55, 0.05) // image right: near the left wrist
    const ownersRight = handPoints(0.46, 0.55, 0.05)
    const crop = vi.fn<Cropper>(() => ({}) as TexImageSource)
    const tr = await loadBodyTracker({ delegate: 'GPU' }, { factory: f.factory, report: report(), crop, clock: f.clock })
    f.cost = { pose: 40, hands: 40, crop: 5 }
    await run(tr, 0, 2100, 100, [])
    expect(tr.handsAroundPose).toBe(true)
    // The owner's left hand is seen in both tiles (first in the right wrist's tile), the right in one.
    f.handsOut = {
      landmarks: [onTile(ownersLeft, 1, rects[1]), onTile(ownersRight, 1, rects[1]), onTile(ownersLeft, 0, rects[0])],
    }
    const fr = await tr.detect(video, 2200)
    expect(crop).toHaveBeenCalled()
    expect(fr.hands).toHaveLength(2)
    const bySide = Object.fromEntries(fr.hands.map((h) => [h.side, h.pts[0]]))
    expect(Object.keys(bySide).sort()).toEqual(['left', 'right'])
    expect(bySide.left).toBeCloseTo(mirrorX(0.54))
    expect(bySide.right).toBeCloseTo(mirrorX(0.46))
  })
})
