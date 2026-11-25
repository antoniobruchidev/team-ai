import { describe, expect, it, vi } from 'vitest'
import {
  FPS_WINDOW_MS,
  FULL_FRAME_ABOVE_FPS,
  HANDS_AROUND_POSE_BELOW_FPS,
  loadBodyTracker,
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
}

function fakes(opts: { failCreate?: Partial<Record<'pose' | 'hands', Delegate[]>>; failFirstDetect?: Delegate } = {}): Fakes {
  const f = { poses: [], handers: [], peak: { pose: 0, hands: 0 }, handsOut: { landmarks: [] }, pose: posePoints() } as unknown as Fakes
  const alive = (k: 'pose' | 'hands') => (k === 'pose' ? f.poses : f.handers).filter((x) => !x.closed).length
  const bump = (k: 'pose' | 'hands') => (f.peak[k] = Math.max(f.peak[k], alive(k)))
  f.factory = {
    pose: vi.fn(async (delegate: Delegate) => {
      if (opts.failCreate?.pose?.includes(delegate)) throw new Error(`no ${delegate} for pose`)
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
          return { landmarks: f.pose ? [f.pose] : [], worldLandmarks: f.pose ? [worldPoints()] : [] }
        }),
        close: () => void (m.closed = true),
      }
      f.poses.push(m)
      bump('pose')
      return m
    }),
    hands: vi.fn(async (delegate: Delegate) => {
      if (opts.failCreate?.hands?.includes(delegate)) throw new Error(`no ${delegate} for hands`)
      const m = {
        delegate,
        closed: false,
        detectForVideo: vi.fn((_src: TexImageSource, _t: number) => f.handsOut),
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

  it('test_below_15_fps_hands_run_around_the_pose_wrists', async () => {
    expect(HANDS_AROUND_POSE_BELOW_FPS).toBe(15)
    expect(FULL_FRAME_ABOVE_FPS).toBe(20)
    expect(FPS_WINDOW_MS).toBe(2000)
    const f = fakes()
    const tile = { tile: true } as unknown as TexImageSource
    const crop = vi.fn<Cropper>(() => tile)
    const tr = await loadBodyTracker({ delegate: 'GPU' }, { factory: f.factory, report: report(), crop })
    f.handsOut = { landmarks: [handPoints(0.7, 0.55)] }
    let t = 0
    // 10 fps for just under 2 s: still full frame.
    for (; t < 1900; t += 100) await tr.detect(video, t)
    expect(tr.handsAroundPose).toBe(false)
    expect(crop).not.toHaveBeenCalled()
    for (; t <= 2000; t += 100) await tr.detect(video, t)
    expect(tr.handsAroundPose).toBe(true)

    // The next frame runs the hand landmarker on a crop around both pose wrists.
    const hands = f.handers[0].detectForVideo
    hands.mockClear()
    crop.mockClear()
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
    const wristX = r0.x + (0.25 * 2 - 0) * r0.w
    const wristY = r0.y + 0.7 * r0.h
    expect(l.pts[0]).toBeCloseTo(mirrorX(wristX))
    expect(l.pts[1]).toBeCloseTo(mapY(wristY))

    // A wrist the pose cannot see gets no crop.
    f.pose![16] = { ...f.pose![16], visibility: 0.1 }
    await tr.detect(video, (t += 100))
    expect(crop.mock.calls[1][1].map((r) => r.side)).toEqual(['left'])
    f.pose![16] = { ...f.pose![16], visibility: 0.95 }

    // Back above 20 fps for 2 s: full frame again.
    for (let end = t + FPS_WINDOW_MS + 100; t < end; t += 40) await tr.detect(video, t)
    expect(tr.handsAroundPose).toBe(false)
    hands.mockClear()
    await tr.detect(video, (t += 40))
    expect(hands).toHaveBeenCalledWith(video, expect.any(Number))
  })
})
