import { act, cleanup, render } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from 'vitest'
import { useGestureSession } from '../store/gestureSession'
import { useCapture, type CaptureResult } from '../moves/capture'
import type { RawBody } from '../moves/bodyTracker'
import type { CameraDeps, CameraTracker } from '../gestures/useCameraGestures'

const body: RawBody = {
  pose: Array.from({ length: 33 }, () => ({ x: 0.5, y: 0.5, z: 0, visibility: 1 })),
  world: null,
  hands: [],
}

let stopTrack: Mock<() => void>
let detach: Mock<() => void>
let frameCbs: (() => void)[]
let tracker: { detect: Mock<() => RawBody>; close: Mock<() => void> }
let camera: CameraDeps
let api: ReturnType<typeof useCapture>
let result: Promise<CaptureResult>

function Host() {
  api = useCapture(camera)
  return null
}

const advance = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)))
/** One video frame: the next requested callback runs. */
const videoFrame = () =>
  act(async () => {
    const cbs = frameCbs
    frameCbs = []
    cbs.forEach((f) => f())
    await vi.advanceTimersByTimeAsync(0)
  })

beforeEach(() => {
  vi.useFakeTimers()
  stopTrack = vi.fn()
  detach = vi.fn()
  frameCbs = []
  tracker = { detect: vi.fn(() => body), close: vi.fn() }
  camera = {
    getUserMedia: vi.fn(async () => ({ getTracks: () => [{ stop: stopTrack, addEventListener: vi.fn() }] }) as unknown as MediaStream),
    loadRuntime: async () => 'runtime-capture-test',
    loadTracker: async () => tracker as unknown as CameraTracker,
    attachVideo: async () => ({ video: { videoWidth: 640, videoHeight: 480 } as HTMLVideoElement, detach }),
    requestFrame: (_v, cb) => {
      frameCbs.push(cb)
      return () => {
        frameCbs = frameCbs.filter((f) => f !== cb)
      }
    },
    now: () => Date.now(),
    cameraPermission: async () => null,
  }
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

describe('recording with a camera of its own', () => {
  it('keeps at most 30 frames in any second, and keeps a 30 ms camera nearly whole', async () => {
    render(<Host />)
    await act(async () => {
      result = api.record({ countdown: 0, ms: 3000, max: 900 })
      await vi.advanceTimersByTimeAsync(0)
    })
    for (let i = 0; i < 100; i++) {
      await advance(30)
      await videoFrame()
    }
    await advance(200)
    const r = await act(async () => result)
    if (!('frames' in r)) throw new Error('no frames')
    const ts = r.frames.map((x) => x.t)
    for (let i = 0; i < ts.length; i++) expect(ts.filter((t) => t >= ts[i] && t < ts[i] + 1000).length).toBeLessThanOrEqual(30)
    expect(ts.length).toBeGreaterThan(80) // 3 s at 33 fps in, 30 fps out: not a halved 15 fps
  })

  it('a gestures start while recording aborts it, says why and releases the camera', async () => {
    render(<Host />)
    await act(async () => {
      result = api.record({ countdown: 0, ms: 3000, max: 120 })
      await vi.advanceTimersByTimeAsync(0)
    })
    await advance(100)
    act(() => useGestureSession.setState({ on: true }))
    expect(await act(async () => result)).toEqual({ error: 'Gestures started, so recording stopped' })
    expect(stopTrack).toHaveBeenCalled()
    act(() => useGestureSession.setState({ on: false }))
  })

  it('counts 3-2-1, records for the time given at most 30 fps, and releases the camera', async () => {
    render(<Host />)
    await act(async () => {
      result = api.record({ countdown: 3, ms: 3000, max: 120 })
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(api.phase).toBe(3)
    await advance(1000)
    expect(api.phase).toBe(2)
    await advance(1000)
    expect(api.phase).toBe(1)
    await advance(1000)
    expect(api.phase).toBe('recording')
    // video frames come every 10 ms (100 fps): the recording keeps 30 a second at most
    for (let i = 0; i < 290; i++) {
      await advance(10)
      await videoFrame()
    }
    await advance(100)
    const r = await act(async () => result)
    expect('frames' in r).toBe(true)
    if (!('frames' in r)) return
    expect(r.frames.length).toBeGreaterThan(60)
    expect(r.frames.length).toBeLessThanOrEqual(90)
    expect(r.frames[0].t).toBe(0)
    expect(stopTrack).toHaveBeenCalled()
    expect(detach).toHaveBeenCalled()
    expect(api.phase).toBe('idle')
  })

  it('never keeps more frames than max', async () => {
    render(<Host />)
    await act(async () => {
      result = api.record({ countdown: 0, ms: 2000, max: 10 })
      await vi.advanceTimersByTimeAsync(0)
    })
    for (let i = 0; i < 100; i++) {
      await advance(20)
      await videoFrame()
    }
    const r = await act(async () => result)
    expect('frames' in r && r.frames.length).toBe(10)
  })

  it('Stop ends it early with what it has; Stop in the countdown cancels', async () => {
    render(<Host />)
    await act(async () => {
      result = api.record({ countdown: 1, ms: 3000, max: 120 })
      await vi.advanceTimersByTimeAsync(0)
    })
    act(() => api.stop())
    expect(await act(async () => result)).toEqual({ cancelled: true })
    expect(stopTrack).toHaveBeenCalled()

    await act(async () => {
      result = api.record({ countdown: 0, ms: 3000, max: 120 })
      await vi.advanceTimersByTimeAsync(0)
    })
    for (let i = 0; i < 10; i++) {
      await advance(40)
      await videoFrame()
    }
    act(() => api.stop())
    const r = await act(async () => result)
    expect('frames' in r && r.frames.length).toBeGreaterThan(5)
  })

  it('reports no body seen, and a blocked camera', async () => {
    tracker.detect.mockReturnValue({ pose: null, world: null, hands: [] })
    render(<Host />)
    await act(async () => {
      result = api.record({ countdown: 0, ms: 500, max: 120 })
      await vi.advanceTimersByTimeAsync(0)
    })
    for (let i = 0; i < 12; i++) {
      await advance(40)
      await videoFrame()
    }
    await advance(200)
    expect(await act(async () => result)).toEqual({ error: expect.stringContaining("Couldn't see you") })

    camera.getUserMedia = vi.fn(async () => {
      throw new DOMException('no', 'NotAllowedError')
    })
    await act(async () => {
      result = api.record({ countdown: 3, ms: 3000, max: 120 })
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(await act(async () => result)).toEqual({ error: expect.stringContaining('Camera blocked') })
    expect(api.phase).toBe('idle')
  })

  it('closing the page part mid-recording releases the camera', async () => {
    const { unmount } = render(<Host />)
    await act(async () => {
      result = api.record({ countdown: 3, ms: 3000, max: 120 })
      await vi.advanceTimersByTimeAsync(0)
    })
    await advance(1000)
    unmount()
    await advance(10)
    expect(stopTrack).toHaveBeenCalled()
    expect(await result).toEqual({ cancelled: true })
  })
})

describe('the live view while recording', () => {
  it('has the camera video and the latest body during the countdown, and nothing once the recording ends', async () => {
    render(<Host />)
    expect(api.live()).toBeNull()
    await act(async () => {
      result = api.record({ countdown: 3, ms: 1000, max: 120 })
      await vi.advanceTimersByTimeAsync(0)
    })
    await videoFrame()
    const during = api.live()
    expect(during?.video.videoWidth).toBe(640)
    expect(during?.frame?.pose).not.toBeNull()
    await advance(5000)
    await act(async () => void (await result))
    expect(api.live()).toBeNull()
  })
})

describe('the camera rate beside the tracking rate', () => {
  it('counts every camera frame, also the ones a slow tracker drops', async () => {
    // a 30 fps camera and a tracker that takes 50 ms: about 30 frames come, about 20 are tracked
    tracker.detect.mockImplementation((() => new Promise<RawBody>((r) => setTimeout(() => r(body), 50))) as never)
    render(<Host />)
    await act(async () => {
      result = api.record({ countdown: 0, ms: 4000, max: 900 })
      await vi.advanceTimersByTimeAsync(0)
    })
    for (let i = 0; i < 100; i++) {
      await advance(33)
      await videoFrame()
    }
    expect(api.stats.cameraFps).toBeGreaterThanOrEqual(28)
    expect(api.stats.fps).toBeLessThanOrEqual(22)
  })
})
