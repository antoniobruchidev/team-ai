import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from 'vitest'
import { gesturesApi, movesApi, type GestureCommand } from '../api/client'
import type { MoveAction } from '../moves/controller'
import CanvasGestures from '../components/CanvasGestures'
import type { GestureAction } from '../gestures/recognizer'
import {
  assignHandIds,
  attachVideo,
  PROMPT_ACK_MS,
  TRACKER_LOAD_MS,
  type CameraDeps,
  type CameraTracker,
  type TrackerHand,
} from '../gestures/useCameraGestures'
import {
  borrowBodyTracker,
  loadBodyRuntime,
  TrackingLost,
  type Delegate,
  type LandmarkerFactory,
  type PageLandmarkers,
  type Point,
  type RawBody,
} from '../moves/bodyTracker'

let resumeAtOnce = true
let nearNow: { moveId: string; ratio: number; next: { moveId: string; ratio: number } | null } | null = null
vi.mock('../moves/matcher', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../moves/matcher')>()
  return {
    ...actual,
    createMoveMatcher: () => ({
      update: () => {
        if (!resumeAtOnce) return null
        resumeAtOnce = false
        return { moveId: 'mr', hand: null, at: null }
      },
      stillHeld: () => false,
      report: () => [],
      reset: () => undefined,
      nearest: () => nearNow,
    }),
  }
})
/** The canvas side of the moves: a pinch's actions reach the same recorder as before. */
const sink = (onActions: (a: GestureAction[]) => void) => (moves: MoveAction[]) =>
  moves.forEach((m) => m.type === 'pinch' && onActions(m.actions))

// ---- fakes ---------------------------------------------------------------------------------------

type Track = { stop: ReturnType<typeof vi.fn>; addEventListener: (ev: string, fn: () => void) => void; fire: (ev: string) => void }
const fakeTrack = (): Track => {
  const on: Record<string, (() => void)[]> = {}
  return {
    stop: vi.fn(),
    addEventListener: (ev, fn) => void (on[ev] ??= []).push(fn),
    fire: (ev) => on[ev]?.forEach((fn) => fn()),
  }
}
const stream = (n = 1) => {
  const tracks: Track[] = Array.from({ length: n }, fakeTrack)
  return { tracks, stream: { getTracks: () => tracks } as unknown as MediaStream }
}

/** A hand whose thumb and index tips meet at (x, y) in camera coordinates (unmirrored, 0..1). */
const hand = (x: number, y: number, pinched = false): TrackerHand => {
  const lm = Array.from({ length: 21 }, () => ({ x, y }))
  lm[0] = { x, y: y + 0.2 } // wrist
  lm[9] = { x, y } // middle finger base: palm size 0.2 high
  const half = pinched ? 0.005 : 0.08
  lm[4] = { x: x - half, y } // thumb tip
  lm[8] = { x: x + half, y } // index tip
  return { landmarks: lm }
}
/** What the tracker reports for a frame with only these hands (no body). */
const body = (h: TrackerHand[]): RawBody => ({ pose: null, world: null, hands: h })

let polls: { slug: string; tab: string; session: string; resolve: (c: GestureCommand | null) => void; reject: (e: unknown) => void }[]
let acks: { slug: string; tab: string; id: string; status: string }[]
let disconnects: { slug: string; tab: string }[]
let frameCbs: (() => void)[]
let tracker: {
  detect: Mock<(v: HTMLVideoElement, t: number) => RawBody | Promise<RawBody>>
  close: Mock<() => void>
  delegate?: 'GPU' | 'CPU'
  msPerFrame?: number | null
}
let hands: TrackerHand[]
let detach: Mock<() => void>
// cameraPermission left out: the browser default (no Permissions API in jsdom) answers null
let deps: Omit<CameraDeps, 'cameraPermission'> & {
  cameraPermission?: CameraDeps['cameraPermission']
  getUserMedia: Mock<(c: MediaStreamConstraints) => Promise<MediaStream>>
  loadRuntime: Mock<() => Promise<unknown>>
  loadTracker: Mock<(runtime: unknown) => Promise<CameraTracker>>
}

const bounds = { left: 100, top: 50, width: 800, height: 600 }

beforeEach(() => {
  vi.useFakeTimers()
  // a paint comes at once here: training waits for one (moveCanvas.test.tsx checks that)
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => queueMicrotask(() => cb(0)))
  polls = []
  acks = []
  disconnects = []
  frameCbs = []
  hands = []
  // A move set with Pause and Resume, and a matcher that answers Resume at once: the session runs
  // and these tests exercise the pinch path through the controller.
  resumeAtOnce = true
  nearNow = null
  vi.spyOn(movesApi, 'list').mockResolvedValue({
    functions: [],
    moves: ['mp', 'mr'].map((id) => ({ id, name: id, place: 'desktop' as const, created_at: 1764000000.5, example_count: 1 })),
    links: { desktop: { pause: 'mp', resume: 'mr' }, mobile: {} },
    idle: { desktop: false, mobile: false },
  })
  vi.spyOn(movesApi, 'get').mockImplementation(async (id) => ({
    id, name: id, place: 'desktop' as const, created_at: 1764000000.5, example_count: 1, examples: [],
  }))
  vi.spyOn(gesturesApi, 'poll').mockImplementation(
    (slug, tab, session) =>
      new Promise((resolve, reject) => {
        polls.push({ slug, tab, session, resolve: (command) => resolve({ command }), reject })
      }),
  )
  vi.spyOn(gesturesApi, 'ack').mockImplementation(async (slug, tab, id, status) => {
    acks.push({ slug, tab, id, status })
  })
  vi.spyOn(gesturesApi, 'disconnect').mockImplementation((slug, tab) => {
    disconnects.push({ slug, tab })
  })
  tracker = { detect: vi.fn((_v: HTMLVideoElement, _t: number): RawBody | Promise<RawBody> => body(hands)), close: vi.fn() }
  detach = vi.fn()
  deps = {
    getUserMedia: vi.fn(async (_c: MediaStreamConstraints) => stream().stream),
    loadRuntime: vi.fn(async (): Promise<unknown> => 'runtime'),
    loadTracker: vi.fn(async (_runtime: unknown): Promise<CameraTracker> => tracker),
    attachVideo: async () => ({ video: { videoWidth: 640, videoHeight: 480 } as HTMLVideoElement, detach }),
    requestFrame: (_video, cb) => {
      frameCbs.push(cb)
      return () => {
        frameCbs = frameCbs.filter((f) => f !== cb)
      }
    },
    now: () => Date.now(),
  }
})

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.restoreAllMocks()
  Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true })
})

const flush = () => act(async () => {
  await vi.advanceTimersByTimeAsync(0)
})
const advance = (ms: number) => act(async () => {
  await vi.advanceTimersByTimeAsync(ms)
})
/** Answers the oldest open poll, then lets the controller act on it. */
const answer = async (command: GestureCommand | null) => {
  const p = polls.shift()
  if (!p) throw new Error('no poll in flight')
  await act(async () => {
    p.resolve(command)
    await vi.advanceTimersByTimeAsync(0)
  })
  return p
}
/** Runs one video frame through the tracker. */
const pump = () => act(async () => {
  const cbs = frameCbs
  frameCbs = []
  cbs.forEach((cb) => cb())
  await vi.advanceTimersByTimeAsync(0)
})

function mount(slug = 'wf', onActions = vi.fn<(a: GestureAction[]) => void>()) {
  const r = render(<CanvasGestures slug={slug} bounds={bounds} onActions={onActions} onMoves={sink(onActions)} camera={deps} />)
  return { ...r, onActions }
}

async function startActive(id = 'c1') {
  const m = mount()
  await flush()
  await answer({ id, action: 'start' })
  await flush()
  return m
}

// ---- tests ---------------------------------------------------------------------------------------

describe('CanvasGestures polling', () => {
  it('polls once at a time with a random tab id and the idle session', async () => {
    mount()
    await flush()
    expect(polls).toHaveLength(1)
    expect(polls[0].slug).toBe('wf')
    expect(polls[0].tab).toMatch(/^[A-Za-z0-9_-]{16,64}$/)
    expect(polls[0].session).toBe('idle')
    await advance(3000)
    expect(polls).toHaveLength(1) // still waiting on the first one
    await answer(null)
    await advance(1000)
    expect(polls).toHaveLength(1)
    expect(gesturesApi.poll).toHaveBeenCalledTimes(2)
  })

  it('does not poll from the phone layout', async () => {
    vi.stubGlobal('matchMedia', (q: string) => ({ matches: q.includes('max-width'), addEventListener() {}, removeEventListener() {} }))
    mount()
    await advance(3000)
    expect(gesturesApi.poll).not.toHaveBeenCalled()
    vi.unstubAllGlobals()
  })
})

describe('CanvasGestures start and stop', () => {
  it('starts the camera once for a new start and acks active once tracking is ready', async () => {
    await startActive()
    expect(deps.getUserMedia).toHaveBeenCalledTimes(1)
    expect(deps.getUserMedia.mock.calls[0][0]).toMatchObject({ audio: false })
    expect(deps.loadTracker).toHaveBeenCalledTimes(1)
    expect(acks).toEqual([expect.objectContaining({ slug: 'wf', id: 'c1', status: 'active' })])
    await pump() // the first frame: the Resume move
    expect(screen.getByText('Gestures on')).toBeTruthy()
    await advance(1000)
    expect(polls[0].session).toBe('active')
  })

  it('a Start gestures button sits where Stop is while gestures are off, and starts them here', async () => {
    mount()
    await flush()
    expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Start gestures' }))
    await flush()
    expect(deps.getUserMedia).toHaveBeenCalledTimes(1)
    expect(acks).toEqual([]) // no phone command to answer
    await pump()
    expect(screen.getByRole('button', { name: 'Stop' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Start gestures' })).toBeNull()
    // the backend hears the camera is on, so a spoken stop reaches this tab
    await answer(null)
    await advance(1000)
    expect(polls[0].session).toBe('active')
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
    await flush()
    expect(screen.getByRole('button', { name: 'Start gestures' })).toBeTruthy()
  })

  it('acks a repeated id again without restarting the camera', async () => {
    await startActive()
    await advance(1000)
    await answer({ id: 'c1', action: 'start' })
    expect(deps.getUserMedia).toHaveBeenCalledTimes(1)
    expect(acks.map((a) => [a.id, a.status])).toEqual([
      ['c1', 'active'],
      ['c1', 'active'],
    ])
  })

  it('acks a new start while already on without restarting', async () => {
    await startActive()
    await advance(1000)
    await answer({ id: 'c2', action: 'start' })
    expect(deps.getUserMedia).toHaveBeenCalledTimes(1)
    expect(acks.at(-1)).toMatchObject({ id: 'c2', status: 'active' })
  })

  it('stop releases the tracks, disposes the tracker, resets the recognizer and acks stopped', async () => {
    const s = stream(2)
    deps.getUserMedia.mockResolvedValueOnce(s.stream)
    hands = [hand(0.5, 0.5)]
    const { onActions } = await startActive()
    await pump()
    onActions.mockClear()
    await advance(1000)
    await answer({ id: 'c2', action: 'stop' })
    s.tracks.forEach((t) => expect(t.stop).toHaveBeenCalled())
    expect(tracker.close).toHaveBeenCalled()
    expect(detach).toHaveBeenCalled()
    expect(acks.at(-1)).toMatchObject({ id: 'c2', status: 'stopped' })
    expect(onActions.mock.calls.flat(2)).toContainEqual(expect.objectContaining({ type: 'cursorLost' }))
    expect(screen.queryByText('Gestures on')).toBeNull()
    expect(document.querySelector('.gesture-cursor')).toBeNull()
  })

  it('a stop for an idle tab just acks stopped', async () => {
    mount()
    await flush()
    await answer({ id: 's1', action: 'stop' })
    expect(deps.getUserMedia).not.toHaveBeenCalled()
    expect(acks).toEqual([expect.objectContaining({ id: 's1', status: 'stopped' })])
  })
})

describe('CanvasGestures unready stop', () => {
  it('a stop that says Pause or Resume went unlinked keeps its message on the chip', async () => {
    const { onActions } = await startActive()
    expect(onActions).toBeDefined()
    await advance(1000)
    await answer({ id: 'u1', action: 'stop', reason: 'unready' })
    expect(acks.at(-1)).toMatchObject({ id: 'u1', status: 'stopped' })
    expect(screen.getByText('Gestures stopped: set Pause and Resume in Settings → Moves')).toBeTruthy()
  })

  it('an ordinary stop shows no message', async () => {
    await startActive()
    await advance(1000)
    await answer({ id: 'u2', action: 'stop' })
    expect(screen.queryByText(/Gestures stopped/)).toBeNull()
  })
})

describe('CanvasGestures permissions', () => {
  it('acks permission_required while the browser prompt is open, then active once allowed', async () => {
    let allow!: (s: MediaStream) => void
    deps.getUserMedia.mockImplementationOnce(() => new Promise((r) => (allow = r)))
    mount()
    await flush()
    await answer({ id: 'c1', action: 'start' })
    expect(acks).toEqual([])
    await advance(PROMPT_ACK_MS)
    expect(acks).toEqual([expect.objectContaining({ id: 'c1', status: 'permission_required' })])
    expect(screen.getByText(/Allow the camera in the browser/)).toBeTruthy()
    await act(async () => {
      allow(stream().stream)
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(acks.at(-1)).toMatchObject({ id: 'c1', status: 'active' })
    expect(screen.queryByText(/Allow the camera in the browser/)).toBeNull()
  })

  it('releases every track of a permission that resolves after stop', async () => {
    let allow!: (s: MediaStream) => void
    deps.getUserMedia.mockImplementationOnce(() => new Promise((r) => (allow = r)))
    mount()
    await flush()
    await answer({ id: 'c1', action: 'start' })
    await advance(PROMPT_ACK_MS)
    await advance(1000)
    await answer({ id: 'c2', action: 'stop' })
    expect(acks.at(-1)).toMatchObject({ id: 'c2', status: 'stopped' })
    expect(screen.queryByText(/Allow the camera/)).toBeNull()
    const late = stream(3)
    await act(async () => {
      allow(late.stream)
      await vi.advanceTimersByTimeAsync(0)
    })
    late.tracks.forEach((t) => expect(t.stop).toHaveBeenCalledTimes(1))
    expect(tracker.close).toHaveBeenCalled() // loaded before the camera, released by the stop
    expect(acks.filter((a) => a.status === 'active')).toEqual([])
  })

  it('releases late tracks when the controller unmounts during the prompt', async () => {
    let allow!: (s: MediaStream) => void
    deps.getUserMedia.mockImplementationOnce(() => new Promise((r) => (allow = r)))
    const { unmount } = mount()
    await flush()
    await answer({ id: 'c1', action: 'start' })
    unmount()
    const late = stream(2)
    await act(async () => {
      allow(late.stream)
      await vi.advanceTimersByTimeAsync(0)
    })
    late.tracks.forEach((t) => expect(t.stop).toHaveBeenCalled())
  })

  it('shows a denial on the desktop, reports it to the phone and retries on Enable camera', async () => {
    deps.getUserMedia.mockRejectedValueOnce(new DOMException('denied', 'NotAllowedError'))
    mount()
    await flush()
    await answer({ id: 'c1', action: 'start' })
    expect(acks).toEqual([expect.objectContaining({ id: 'c1', status: 'permission_required' })])
    expect(screen.getByText(/Camera blocked/)).toBeTruthy()
    await advance(1000)
    expect(polls[0].session).toBe('starting')
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Enable camera' }))
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(deps.getUserMedia).toHaveBeenCalledTimes(2)
    expect(acks.at(-1)).toMatchObject({ id: 'c1', status: 'active' })
    await flush() // the moves are learned
    await pump()
    expect(screen.getByText('Gestures on')).toBeTruthy()
  })

  it('a stop clears the enable prompt', async () => {
    deps.getUserMedia.mockRejectedValueOnce(new DOMException('denied', 'NotAllowedError'))
    mount()
    await flush()
    await answer({ id: 'c1', action: 'start' })
    await advance(1000)
    await answer({ id: 'c2', action: 'stop' })
    expect(screen.queryByRole('button', { name: 'Enable camera' })).toBeNull()
    expect(acks.at(-1)).toMatchObject({ id: 'c2', status: 'stopped' })
  })

  it('reports a missing camera as unavailable', async () => {
    deps.getUserMedia.mockRejectedValueOnce(new DOMException('none', 'NotFoundError'))
    mount()
    await flush()
    await answer({ id: 'c1', action: 'start' })
    expect(acks).toEqual([expect.objectContaining({ id: 'c1', status: 'unavailable' })])
    expect(screen.getByText(/Camera unavailable/)).toBeTruthy()
  })

  it.each([
    ['the model or runtime', 'loadRuntime'],
    ['the hand landmarker', 'loadTracker'],
  ] as const)('reports %s failing to load as its own status, and never opens the camera', async (_what, which) => {
    deps[which].mockRejectedValueOnce(new Error('404 model'))
    mount()
    await flush()
    await answer({ id: 'c1', action: 'start' })
    expect(acks).toEqual([expect.objectContaining({ id: 'c1', status: 'tracking_failed' })])
    expect(screen.getByText(/Hand tracking could not load/)).toBeTruthy()
    expect(screen.queryByText(/Camera unavailable/)).toBeNull()
    expect(deps.getUserMedia).not.toHaveBeenCalled()
  })
})

describe('CanvasGestures fix round', () => {
  it('tells an insecure page apart and reports unavailable to the phone', async () => {
    const saved = Object.getOwnPropertyDescriptor(navigator, 'mediaDevices')
    Object.defineProperty(navigator, 'mediaDevices', { value: undefined, configurable: true })
    const { getUserMedia: _drop, ...rest } = deps
    void _drop
    render(<CanvasGestures slug="wf" bounds={bounds} onActions={vi.fn()} camera={rest} />)
    await flush()
    await answer({ id: 'c1', action: 'start' })
    expect(acks).toEqual([expect.objectContaining({ id: 'c1', status: 'unavailable' })])
    expect(screen.getByText('The camera needs HTTPS or localhost')).toBeTruthy()
    if (saved) Object.defineProperty(navigator, 'mediaDevices', saved)
    else delete (navigator as { mediaDevices?: unknown }).mediaDevices
  })

  it('acks permission_required at once when the permission query says prompt', async () => {
    deps.getUserMedia.mockImplementationOnce(() => new Promise(() => {}))
    deps.cameraPermission = async () => 'prompt'
    mount()
    await flush()
    await answer({ id: 'c1', action: 'start' })
    await flush()
    expect(acks).toEqual([expect.objectContaining({ id: 'c1', status: 'permission_required' })])
    expect(screen.getByText(/Allow the camera in the browser/)).toBeTruthy()
  })

  it('does not ack early when the permission query says granted, even if the camera is slow', async () => {
    let allow!: (s: MediaStream) => void
    deps.getUserMedia.mockImplementationOnce(() => new Promise((r) => (allow = r)))
    deps.cameraPermission = async () => 'granted'
    mount()
    await flush()
    await answer({ id: 'c1', action: 'start' })
    await advance(PROMPT_ACK_MS * 3)
    expect(acks).toEqual([])
    await act(async () => {
      allow(stream().stream)
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(acks).toEqual([expect.objectContaining({ id: 'c1', status: 'active' })])
  })

  it('falls back to the timer when the permission query throws', async () => {
    deps.getUserMedia.mockImplementationOnce(() => new Promise(() => {}))
    deps.cameraPermission = async () => {
      throw new TypeError('camera is not a valid permission name')
    }
    mount()
    await flush()
    await answer({ id: 'c1', action: 'start' })
    await flush()
    expect(acks).toEqual([])
    await advance(PROMPT_ACK_MS)
    expect(acks).toEqual([expect.objectContaining({ id: 'c1', status: 'permission_required' })])
  })

  it('a camera that ends by itself closes the session as unavailable', async () => {
    const s = stream(2)
    deps.getUserMedia.mockResolvedValueOnce(s.stream)
    hands = [hand(0.5, 0.5)]
    const { onActions } = await startActive()
    await pump()
    onActions.mockClear()
    await act(async () => {
      s.tracks[0].fire('ended')
      await vi.advanceTimersByTimeAsync(0)
    })
    s.tracks.forEach((t) => expect(t.stop).toHaveBeenCalled())
    expect(tracker.close).toHaveBeenCalled()
    expect(onActions.mock.calls.flat(2)).toContainEqual(expect.objectContaining({ type: 'cursorLost' }))
    expect(screen.getByText(/Camera unavailable/)).toBeTruthy()
    expect(acks.at(-1)).toMatchObject({ id: 'c1', status: 'unavailable' })
  })

  it('drops a tracker result that is not newer than the last emitted frame', async () => {
    let finish!: (b: RawBody) => void
    tracker.detect.mockImplementation(() => new Promise((r) => (finish = r)))
    const { onActions } = await startActive()
    await pump() // inference starts at t0
    await advance(400) // the watchdog emits empty frames stamped later than t0
    onActions.mockClear()
    await act(async () => {
      finish(body([hand(0.5, 0.5)]))
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(onActions.mock.calls.flat(2).filter((a: GestureAction) => a.type === 'cursor')).toEqual([])
  })
})

describe('attachVideo', () => {
  it('keeps the capture video in the DOM, hidden but not display:none, and removes it on detach', async () => {
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined)
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {})
    const { video, detach: off } = await attachVideo({} as MediaStream)
    expect(document.body.contains(video)).toBe(true)
    expect(video.getAttribute('aria-hidden')).toBe('true')
    expect(video.style.display).not.toBe('none')
    expect(video.style.opacity).toBe('0')
    expect(video.style.pointerEvents).toBe('none')
    expect(video.style.position).toBe('fixed')
    off()
    expect(document.body.contains(video)).toBe(false)
  })

  it('removes the video when play is refused', async () => {
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockRejectedValue(new DOMException('gesture', 'NotAllowedError'))
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {})
    await expect(attachVideo({} as MediaStream)).rejects.toThrow()
    expect(document.querySelector('video')).toBeNull()
  })
})

describe('CanvasGestures scope changes', () => {
  it('a workflow change releases the camera, disconnects the old tab and ignores its late command', async () => {
    const s = stream()
    deps.getUserMedia.mockResolvedValueOnce(s.stream)
    const { rerender, onActions } = await startActive()
    const oldTab = acks[0].tab
    await advance(1000)
    const oldPoll = polls.shift()!
    rerender(<CanvasGestures slug="other" bounds={bounds} onActions={onActions} onMoves={sink(onActions)} camera={deps} />)
    await flush()
    expect(s.tracks[0].stop).toHaveBeenCalled()
    expect(disconnects).toContainEqual({ slug: 'wf', tab: oldTab })
    await act(async () => {
      oldPoll.resolve({ id: 'late', action: 'start' })
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(deps.getUserMedia).toHaveBeenCalledTimes(1)
    expect(acks.find((a) => a.id === 'late')).toBeUndefined()
    const next = polls.at(-1)!
    expect(next.slug).toBe('other')
    expect(next.tab).not.toBe(oldTab)
    expect(next.session).toBe('idle')
  })

  it('a hidden tab releases the camera, disconnects and stops polling', async () => {
    const s = stream()
    deps.getUserMedia.mockResolvedValueOnce(s.stream)
    await startActive()
    const tab = acks[0].tab
    Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true })
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'))
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(s.tracks[0].stop).toHaveBeenCalled()
    expect(disconnects).toContainEqual({ slug: 'wf', tab })
    const calls = vi.mocked(gesturesApi.poll).mock.calls.length
    await advance(5000)
    expect(vi.mocked(gesturesApi.poll).mock.calls.length).toBe(calls)
    Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true })
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'))
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(vi.mocked(gesturesApi.poll).mock.calls.length).toBe(calls + 1)
  })

  it('a canvas change inside the workflow resets the recognizer and keeps the camera on', async () => {
    const s = stream()
    deps.getUserMedia.mockResolvedValueOnce(s.stream)
    hands = [hand(0.5, 0.5)]
    const onActions = vi.fn<(a: GestureAction[]) => void>()
    const { rerender } = render(<CanvasGestures slug="wf" bounds={bounds} canvasKey="root" onActions={onActions} onMoves={sink(onActions)} camera={deps} />)
    await flush()
    await answer({ id: 'c1', action: 'start' })
    await flush()
    await pump()
    onActions.mockClear()
    rerender(<CanvasGestures slug="wf" bounds={bounds} canvasKey="box-1" onActions={onActions} onMoves={sink(onActions)} camera={deps} />)
    await flush()
    expect(onActions.mock.calls.flat(2)).toContainEqual(expect.objectContaining({ type: 'cursorLost' }))
    expect(s.tracks[0].stop).not.toHaveBeenCalled()
    expect(disconnects).toEqual([])
  })

  it('unmount releases the camera and disconnects', async () => {
    const s = stream()
    deps.getUserMedia.mockResolvedValueOnce(s.stream)
    const { unmount } = await startActive()
    const tab = acks[0].tab
    unmount()
    expect(s.tracks[0].stop).toHaveBeenCalled()
    expect(tracker.close).toHaveBeenCalled()
    expect(disconnects).toContainEqual({ slug: 'wf', tab })
  })

  it('stops the camera after losing the backend for longer than the lease', async () => {
    const s = stream()
    deps.getUserMedia.mockResolvedValueOnce(s.stream)
    hands = [hand(0.5, 0.5)]
    const { onActions } = await startActive()
    await pump()
    for (let i = 0; i < 4; i++) {
      await advance(1000)
      polls.shift()!.reject(new TypeError('Failed to fetch'))
      await flush()
    }
    expect(s.tracks[0].stop).not.toHaveBeenCalled()
    for (let i = 0; i < 3; i++) {
      await advance(1000)
      polls.shift()?.reject(new TypeError('Failed to fetch'))
      await flush()
    }
    expect(s.tracks[0].stop).toHaveBeenCalled()
    expect(onActions.mock.calls.flat(2)).toContainEqual(expect.objectContaining({ type: 'cursorLost' }))
    expect(screen.getByText(/Lost contact with TeamAI/)).toBeTruthy()
  })
})

describe('CanvasGestures frames', () => {
  it('mirrors the camera, maps it into the canvas and draws a cursor that ignores the pointer', async () => {
    hands = [hand(0.25, 0.5)] // left of the camera image is the user's right: right of the canvas
    const { onActions } = await startActive()
    await pump()
    const cursor = onActions.mock.calls.flat(2).find((a: GestureAction) => a.type === 'cursor') as Extract<GestureAction, { type: 'cursor' }>
    expect(cursor.x).toBeCloseTo(((0.75 - 0.1) / 0.8) * 800, 0)
    expect(cursor.y).toBeCloseTo(((0.5 - 0.1) / 0.8) * 600, 0)
    const el = document.querySelector('.gesture-cursor') as HTMLElement
    expect(el).toBeTruthy()
    expect(el.closest('.gesture-layer')).toBeTruthy()
  })

  it('in moves mode the cursor is the pointer, and pinch cursors are not drawn', async () => {
    hands = [hand(0.25, 0.5)]
    const seen: MoveAction[] = []
    const r = render(
      <CanvasGestures
        slug="wf"
        bounds={bounds}
        onActions={vi.fn()}
        onMoves={(m) => void seen.push(...m)}
        camera={deps}
      />,
    )
    await flush()
    await answer({ id: 'c1', action: 'start' })
    await flush()
    await pump()
    const pointer = seen.filter((m): m is Extract<MoveAction, { type: 'pointer' }> => m.type === 'pointer').at(-1)!
    expect(pointer.at).not.toBeNull()
    const cursors = [...document.querySelectorAll<HTMLElement>('.gesture-cursor')]
    expect(cursors).toHaveLength(1)
    expect(cursors[0].style.transform).toBe(`translate(${pointer.at!.x * bounds.width}px, ${pointer.at!.y * bounds.height}px)`)
    // the pinch cursor (thumb and index midpoint) would sit elsewhere: the fingertip is not it
    const pc = seen.flatMap((m) => (m.type === 'pinch' ? m.actions : [])).find((a) => a.type === 'cursor') as Extract<GestureAction, { type: 'cursor' }> | undefined
    expect(pc).toBeDefined() // the canvas was given a pinch cursor...
    expect(cursors[0].style.transform).not.toBe(`translate(${pc!.x}px, ${pc!.y}px)`) // ...and does not draw it
    r.unmount()
  })

  it('runs one inference at a time and drops results from a stopped session', async () => {
    let finish!: (b: RawBody) => void
    tracker.detect.mockImplementation(() => new Promise((r) => (finish = r)))
    const { onActions } = await startActive()
    await pump()
    await pump()
    await pump()
    expect(tracker.detect).toHaveBeenCalledTimes(1)
    await advance(1000)
    await answer({ id: 'c2', action: 'stop' })
    onActions.mockClear()
    await act(async () => {
      finish(body([hand(0.5, 0.5)]))
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(onActions.mock.calls.flat(2).filter((a: GestureAction) => a.type === 'cursor')).toEqual([])
  })

  it('feeds an empty frame when the tracker stalls, so a lost hand is reported', async () => {
    hands = [hand(0.5, 0.5)]
    const { onActions } = await startActive()
    await pump()
    onActions.mockClear()
    await advance(400) // no frames arrive
    expect(onActions.mock.calls.flat(2)).toContainEqual(expect.objectContaining({ type: 'cursorLost' }))
  })
})

describe('assignHandIds', () => {
  it('keeps ids by nearest neighbour, whatever the result order', () => {
    let n = 0
    const next = () => `h${++n}`
    const a = assignHandIds([], [{ x: 0.2, y: 0.5 }, { x: 0.8, y: 0.5 }], next)
    expect(a.map((h) => h.id)).toEqual(['h1', 'h2'])
    const b = assignHandIds(a, [{ x: 0.79, y: 0.5 }, { x: 0.21, y: 0.5 }], next)
    expect(b.map((h) => h.id)).toEqual(['h2', 'h1'])
    const c = assignHandIds(b, [{ x: 0.22, y: 0.5 }], next)
    expect(c.map((h) => h.id)).toEqual(['h1'])
    const d = assignHandIds(c, [{ x: 0.22, y: 0.5 }, { x: 0.7, y: 0.5 }], next)
    expect(d.map((h) => h.id)).toEqual(['h1', 'h3'])
  })
})

describe('CanvasGestures tracking stats', () => {
  it('test_the_chip_shows_delegate_and_fps', async () => {
    Object.assign(tracker, { delegate: 'GPU', msPerFrame: 21.4 })
    hands = [hand(0.5, 0.5)]
    await startActive()
    await pump()
    expect(screen.getByText('Gestures on · GPU · 21 ms')).toBeTruthy() // no rate before a whole window
    for (let i = 0; i < 80; i++) {
      await advance(35)
      await pump()
    }
    expect(screen.getByText(/^Gestures on · GPU · (2[6-9]|30) fps · 21 ms$/)).toBeTruthy()
    // The delegate the tracker ends up on is the one named (a GPU failure falls back to the CPU).
    tracker.delegate = 'CPU'
    for (let i = 0; i < 20; i++) {
      await advance(35)
      await pump()
    }
    expect(screen.getByText(/^Gestures on · CPU · \d+ fps · 21 ms$/)).toBeTruthy()
  })

  it('the paused chip shows the same delegate and rate', async () => {
    resumeAtOnce = false
    Object.assign(tracker, { delegate: 'GPU', msPerFrame: 21.4 })
    hands = [hand(0.5, 0.5)]
    await startActive()
    await pump()
    expect(screen.getByText('Paused — do your Resume move · GPU · 21 ms')).toBeTruthy()
    for (let i = 0; i < 80; i++) {
      await advance(35)
      await pump()
    }
    expect(screen.getByText(/^Paused — do your Resume move · GPU · (2[6-9]|30) fps · 21 ms$/)).toBeTruthy()
  })

  it('the chip names the closest move and how far it is from its limit', async () => {
    resumeAtOnce = false
    hands = [hand(0.5, 0.5)]
    await startActive()
    await pump()
    expect(screen.queryByText(/closest:/)).toBeNull()
    nearNow = { moveId: 'mr', ratio: 0.93, next: { moveId: 'mp', ratio: 1.02 } }
    for (let i = 0; i < 10; i++) {
      await advance(35)
      await pump()
    }
    // a move fires under 1× and when it is under 0.8 of the runner-up: 0.9 against 1.0 is not
    expect(screen.getByText('closest: mr 0.9× its limit · next: mp 1.0× (a move needs to be under 1.0× and 0.8× of the next)')).toBeTruthy()
  })

  it('failed detections are not counted as frames', async () => {
    tracker.delegate = 'GPU'
    tracker.detect.mockImplementation(() => {
      throw new Error('WebGL: CONTEXT_LOST_WEBGL')
    })
    await startActive()
    for (let i = 0; i < 80; i++) {
      await advance(35)
      await pump()
    }
    expect(screen.getByText('Gestures on · GPU')).toBeTruthy() // no "30 fps" from failures
  })

  it('a tracker whose tracking is lost ends the session as tracker-failed, camera released', async () => {
    const s = stream(1)
    deps.getUserMedia.mockResolvedValueOnce(s.stream)
    tracker.delegate = 'CPU'
    await startActive()
    tracker.detect.mockImplementation(() => {
      throw new TrackingLost('gone')
    })
    await pump()
    expect(screen.getByText(/Hand tracking could not load/)).toBeTruthy()
    s.tracks.forEach((t) => expect(t.stop).toHaveBeenCalled())
    expect(detach).toHaveBeenCalled()
    expect(tracker.close).toHaveBeenCalled()
  })

  it('test_gpu_then_cpu_dying_ends_the_session_and_the_next_start_is_tracker_failed', async () => {
    // The real body tracker on fake MediaPipe landmarkers.
    const made: { kind: string; delegate: Delegate; closed: boolean }[] = []
    const failing = new Set<Delegate>()
    let cpuCreates = true
    const pose: Point[] = Array.from({ length: 33 }, () => ({ x: 0.5, y: 0.5, z: 0, visibility: 0.9 }))
    const factory: LandmarkerFactory = {
      pose: async (delegate) => {
        if (delegate === 'CPU' && !cpuCreates) throw new Error('no CPU')
        const m = { kind: 'pose', delegate, closed: false }
        made.push(m)
        return {
          detectForVideo: () => {
            if (failing.has(delegate)) throw new Error('WebGL: CONTEXT_LOST_WEBGL')
            return { landmarks: [pose], worldLandmarks: [pose] }
          },
          close: () => void (m.closed = true),
        }
      },
      hands: async (delegate) => {
        const m = { kind: 'hands', delegate, closed: false }
        made.push(m)
        return { detectForVideo: () => ({ landmarks: [] }), close: () => void (m.closed = true) }
      },
    }
    const loadRuntime = vi.fn(() => loadBodyRuntime('GPU', { factory, report: () => {} }))
    deps.loadRuntime = loadRuntime
    deps.loadTracker = vi.fn(async (rt: unknown) => borrowBodyTracker(rt as PageLandmarkers, { report: () => {} }))
    const s = stream(1)
    deps.getUserMedia.mockResolvedValueOnce(s.stream)
    await startActive()
    await pump()
    expect(screen.getByText(/^Gestures on · GPU/)).toBeTruthy()
    // GPU dies after its first frames: three failures in a row switch to the CPU.
    failing.add('GPU')
    for (let i = 0; i < 3; i++) {
      await advance(35)
      await pump()
    }
    await advance(600)
    await pump()
    expect(screen.getByText(/^Gestures on · CPU/)).toBeTruthy()
    // The CPU dies too: the session ends as tracker-failed, camera released.
    failing.add('CPU')
    for (let i = 0; i < 3; i++) {
      await advance(35)
      await pump()
    }
    expect(screen.getByText(/Hand tracking could not load/)).toBeTruthy()
    s.tracks.forEach((t) => expect(t.stop).toHaveBeenCalled())
    expect(made.filter((m) => !m.closed)).toEqual([])
    // The next start does not pretend: tracker-failed, and the camera is never asked.
    cpuCreates = false
    deps.getUserMedia.mockClear()
    await advance(1000)
    await answer({ id: 'c2', action: 'start' })
    await flush()
    expect(acks.at(-1)).toMatchObject({ id: 'c2', status: expect.stringMatching(/fail/) })
    expect(deps.getUserMedia).not.toHaveBeenCalled()
    expect(screen.queryByText(/^Gestures on/)).toBeNull()
  })

  it('passes every body frame to onBody, empty ones from the watchdog included', async () => {
    const { renderHook } = await import('@testing-library/react')
    const { useCameraGestures } = await import('../gestures/useCameraGestures')
    const onBody = vi.fn()
    hands = [hand(0.5, 0.5)]
    const h = renderHook(() => useCameraGestures({ onFrame: () => {}, onReset: () => {}, onBody, deps }))
    await act(async () => {
      await h.result.current.start()
    })
    await pump()
    expect(onBody).toHaveBeenCalledTimes(1)
    const f = onBody.mock.calls[0][0]
    expect(f.hands).toHaveLength(1)
    expect(f.hands[0].pts).toBeInstanceOf(Float32Array)
    await advance(2000)
    expect(onBody.mock.calls.at(-1)![0]).toMatchObject({ pose: null, world: null, hands: [] })
    h.unmount()
  })
})

describe('CanvasGestures final fix wave', () => {
  it('loads hand tracking before it asks for the camera', async () => {
    let ready!: (t: CameraTracker) => void
    deps.loadTracker.mockImplementationOnce(() => new Promise((r) => (ready = r)))
    mount()
    await flush()
    await answer({ id: 'c1', action: 'start' })
    expect(deps.loadRuntime).toHaveBeenCalledTimes(1)
    expect(screen.getByText('Loading body and hand tracking…')).toBeTruthy()
    expect(deps.getUserMedia).not.toHaveBeenCalled()
    await advance(1000)
    expect(polls[0].session).toBe('starting')
    await act(async () => {
      ready(tracker)
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(deps.getUserMedia).toHaveBeenCalledTimes(1)
    expect(acks).toEqual([expect.objectContaining({ id: 'c1', status: 'active' })])
  })

  it('a prompt shown after the tracker loaded is still reported to the phone', async () => {
    let ready!: (t: CameraTracker) => void
    deps.loadTracker.mockImplementationOnce(() => new Promise((r) => (ready = r)))
    deps.getUserMedia.mockImplementationOnce(() => new Promise(() => {}))
    deps.cameraPermission = async () => 'prompt'
    mount()
    await flush()
    await answer({ id: 'c1', action: 'start' })
    await advance(PROMPT_ACK_MS * 2)
    expect(acks).toEqual([]) // still loading: no prompt yet
    await act(async () => {
      ready(tracker)
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(acks).toEqual([expect.objectContaining({ id: 'c1', status: 'permission_required' })])
  })

  it('a tracker slower than the wait tells the phone so, and the camera never turns on for it', async () => {
    let ready!: (t: CameraTracker) => void
    deps.loadTracker.mockImplementationOnce(() => new Promise((r) => (ready = r)))
    mount()
    await flush()
    await answer({ id: 'c1', action: 'start' })
    await advance(TRACKER_LOAD_MS - 1)
    expect(acks).toEqual([])
    await advance(1)
    expect(acks).toEqual([expect.objectContaining({ id: 'c1', status: 'tracking_slow' })])
    expect(screen.getByText(/Hand tracking is taking long to load/)).toBeTruthy()
    await act(async () => {
      ready(tracker)
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(tracker.close).toHaveBeenCalled()
    expect(deps.getUserMedia).not.toHaveBeenCalled()
    expect(acks).toHaveLength(1)
    // The next start finds the runtime loaded.
    await advance(1000)
    await answer({ id: 'c2', action: 'start' })
    await flush()
    expect(deps.loadRuntime).toHaveBeenCalledTimes(1)
    expect(acks.at(-1)).toMatchObject({ id: 'c2', status: 'active' })
  })

  it('loads the MediaPipe runtime once per page, a tracker per start', async () => {
    await startActive()
    await advance(1000)
    await answer({ id: 's1', action: 'stop' })
    await advance(1000)
    await answer({ id: 'c2', action: 'start' })
    await flush()
    expect(acks.at(-1)).toMatchObject({ id: 'c2', status: 'active' })
    expect(deps.loadRuntime).toHaveBeenCalledTimes(1)
    expect(deps.loadTracker).toHaveBeenCalledTimes(2)
    expect(deps.loadTracker).toHaveBeenLastCalledWith('runtime')
  })

  it('a runtime that failed to load is tried again on the next start', async () => {
    deps.loadRuntime.mockRejectedValueOnce(new Error('wasm compile'))
    mount()
    await flush()
    await answer({ id: 'c1', action: 'start' })
    expect(acks.at(-1)).toMatchObject({ id: 'c1', status: 'tracking_failed' })
    await advance(1000)
    await answer({ id: 'c2', action: 'start' })
    await flush()
    expect(deps.loadRuntime).toHaveBeenCalledTimes(2)
    expect(acks.at(-1)).toMatchObject({ id: 'c2', status: 'active' })
  })

  it('Stop on the desktop releases the camera and tells the backend the start is over', async () => {
    const s = stream()
    deps.getUserMedia.mockResolvedValueOnce(s.stream)
    await startActive()
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(s.tracks[0].stop).toHaveBeenCalled()
    expect(acks.at(-1)).toMatchObject({ id: 'c1', status: 'stopped' })
    expect(screen.queryByText('Gestures on')).toBeNull()
    await advance(1000)
    expect(polls[0].session).toBe('idle')
  })

  it('Stop while loading or asking for the camera ends the start, with no later answer', async () => {
    let allow!: (s: MediaStream) => void
    deps.getUserMedia.mockImplementationOnce(() => new Promise((r) => (allow = r)))
    mount()
    await flush()
    await answer({ id: 'c1', action: 'start' })
    await advance(PROMPT_ACK_MS)
    expect(screen.getByText(/Allow the camera in the browser/)).toBeTruthy()
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(screen.queryByText(/Allow the camera in the browser/)).toBeNull()
    expect(acks.at(-1)).toMatchObject({ id: 'c1', status: 'stopped' })
    const late = stream()
    await act(async () => {
      allow(late.stream)
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(late.tracks[0].stop).toHaveBeenCalled()
    expect(acks.map((a) => a.status)).toEqual(['permission_required', 'stopped'])

    deps.loadTracker.mockImplementationOnce(() => new Promise(() => {}))
    await advance(1000)
    await answer({ id: 'c2', action: 'start' })
    expect(screen.getByText('Loading body and hand tracking…')).toBeTruthy()
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(acks.at(-1)).toMatchObject({ id: 'c2', status: 'stopped' })
    expect(screen.queryByText('Loading body and hand tracking…')).toBeNull()
  })

  it('Stop after a voice stop sends no second answer', async () => {
    deps.loadTracker.mockImplementationOnce(() => new Promise(() => {}))
    // a start is loading, then the enable path is not involved: only a voice start
    mount()
    await flush()
    await answer({ id: 'c1', action: 'start' })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
      await vi.advanceTimersByTimeAsync(0)
    })
    await advance(1000)
    await answer({ id: 's1', action: 'stop' })
    expect(acks.map((a) => [a.id, a.status])).toEqual([
      ['c1', 'stopped'],
      ['s1', 'stopped'],
    ])
    expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull()
  })

  it('a touch screen at desktop width does not count as a desktop tab', async () => {
    vi.stubGlobal('matchMedia', (q: string) => ({
      matches: q === '(pointer: fine)' ? false : false,
      addEventListener() {},
      removeEventListener() {},
    }))
    mount()
    await advance(3000)
    expect(gesturesApi.poll).not.toHaveBeenCalled()
    vi.unstubAllGlobals()
  })

  it('a desktop with a fine pointer polls', async () => {
    vi.stubGlobal('matchMedia', (q: string) => ({
      matches: q === '(pointer: fine)',
      addEventListener() {},
      removeEventListener() {},
    }))
    mount()
    await flush()
    expect(gesturesApi.poll).toHaveBeenCalledTimes(1)
    vi.unstubAllGlobals()
  })

  it('makes the tab id from crypto.getRandomValues when randomUUID is missing', async () => {
    const real = globalThis.crypto
    vi.stubGlobal('crypto', { getRandomValues: <T extends ArrayBufferView>(a: T) => real.getRandomValues(a as never) as T })
    const random = vi.spyOn(Math, 'random')
    mount()
    await flush()
    expect(polls[0].tab).toMatch(/^[A-Za-z0-9_-]{24}$/)
    expect(random).not.toHaveBeenCalled()
    vi.unstubAllGlobals()
  })
})
