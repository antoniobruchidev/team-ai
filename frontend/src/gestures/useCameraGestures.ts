/**
 * The desktop webcam and the local hand tracker, for CanvasGestures.
 *
 * Everything stays in the browser: frames go from the camera to MediaPipe's Pose and Hand
 * Landmarkers (served from this origin, GPU delegate first, CPU fallback: moves/bodyTracker) and
 * only body and hand positions come out. Each start() opens a
 * session: it loads hand tracking first (the runtime once per page, then a tracker) and only then
 * asks for the camera, so the camera light never comes on for a tracker that cannot run. A tracker
 * not ready within TRACKER_LOAD_MS ends that start ('tracker-slow'; the load goes on in the
 * background for the next start), one that fails ends it as 'tracker-failed'; so does a tracker
 * whose tracking dies mid-session (TrackingLost: GPU and CPU both failed), camera released. stop(), a failed
 * start and unmount close the session. Anything that resolves for a closed session
 * (a late permission, a late model load, a late inference) is released and ignored, so a camera
 * permission granted after "stop gestures" still has every one of its tracks stopped.
 *
 * Output: onFrame gets one TrackedFrame per processed video frame (zero hands included), with hand
 * ids kept by nearest neighbour, x already mirrored once, and both axes normalized to 0..1 of the
 * usable camera area. onBody gets the same frame's BodyFrame (pose, world, hands with the same
 * ids). No smoothing here: the recognizer smooths. A watchdog sends an empty frame (to both) when
 * no tracker result has arrived for TRACKING_LOSS_MS. onReset is called whenever the session
 * closes, so the caller can reset its recognizer. `stats` gives the frame rate over the last
 * FPS_WINDOW_MS and the delegate in use, for the chip.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import {
  borrowBodyTracker,
  createFrameBuilder,
  emptyBodyFrame,
  loadBodyRuntime,
  RateMeter,
  TrackingLost,
  type BodyFrame,
  type Delegate,
  type PageLandmarkers,
  type RawBody,
} from '../moves/bodyTracker'
import type { TrackedFrame } from './hands'
import { TRACKING_LOSS_MS } from './recognizer'

export type CameraStatus =
  | 'idle'
  | 'requesting'
  | 'loading'
  | 'active'
  | 'permission-required'
  | 'unavailable'
  /** No camera API at all: the page is not a secure context (HTTPS or localhost). */
  | 'insecure'
  /** Hand tracking (runtime, model or landmarker) could not load; the camera was never asked. */
  | 'tracker-failed'
  /** Hand tracking was not ready within TRACKER_LOAD_MS; the camera was never asked. */
  | 'tracker-slow'

export { assignHandIds, CAMERA_MARGIN, measureHand } from './hands'
export type { TrackedFrame, TrackedHand, TrackerHand } from './hands'

/** A session's tracker: body and hands of one video frame, before mirroring. */
export interface CameraTracker {
  /** One inference on the current video frame; `t` is a strictly increasing ms timestamp. */
  detect(video: HTMLVideoElement, t: number): RawBody | Promise<RawBody>
  /** Ends the session's use of the model. */
  close(): void
  /** The delegate it runs on, when it can say (it may change once, GPU to CPU). */
  readonly delegate?: Delegate
  /** Average detection time in ms over the last couple of seconds, when it can say. */
  readonly msPerFrame?: number | null
}

/** Tracking speed for the chip: frames per second over the last FPS_WINDOW_MS (0 until a whole
 *  window has been seen) and the delegate in use. */
export interface TrackingStats {
  fps: number
  delegate: Delegate | null
  /** Average detection time per frame in ms (rounded), null when unknown. */
  msPerFrame: number | null
  /** Frames per second the camera delivers, tracked or dropped (0 until a whole window is seen):
   *  beside `fps`, it says whether the camera or the tracking is the slow part. */
  cameraFps: number
}

/** What the hook needs from the browser; tests inject fakes. */
export interface CameraDeps {
  getUserMedia: (c: MediaStreamConstraints) => Promise<MediaStream>
  /** Loads the tracking runtime (WASM, model). Called once per page for each loader function and
   *  cached; a failed load is tried again on the next start. */
  loadRuntime: () => Promise<unknown>
  /** A tracker for one session, from the loaded runtime. */
  loadTracker: (runtime: unknown) => Promise<CameraTracker>
  /** Plays the stream in a (detached) video element; detach() clears it. */
  attachVideo: (stream: MediaStream) => Promise<{ video: HTMLVideoElement; detach: () => void }>
  /** Calls `cb` once at the next video frame; returns a cancel. */
  requestFrame: (video: HTMLVideoElement, cb: () => void) => () => void
  now: () => number
  /** The camera permission's state, or null when the browser cannot say (query missing or throwing). */
  cameraPermission: () => Promise<PermissionState | null>
}

/** How long a camera request may stay unanswered before the phone is told permission is needed. */
export const PROMPT_ACK_MS = 1000
/** How long hand tracking may take to load before a start gives up: the phone waits 8 s for an
 *  answer, and the command can take a poll interval to arrive. */
export const TRACKER_LOAD_MS = 5000
const WATCHDOG_MS = 50

export { HAND_MODEL_URL as MODEL_URL, WASM_URL } from '../moves/bodyTracker'
/** How often the chip's frame rate may change. */
const STATS_MS = 500

// ---- browser defaults -------------------------------------------------------------------------

/** The page's body landmarkers (pose and hands, GPU first): see moves/bodyTracker. */
const loadBodyLandmarkers = (): Promise<unknown> => loadBodyRuntime('GPU')
const borrowBody = async (runtime: unknown): Promise<CameraTracker> => borrowBodyTracker(runtime as PageLandmarkers)

/** Loaded runtimes, by loader: one load per page (a failed one is forgotten, to be tried again). */
const runtimes = new WeakMap<() => Promise<unknown>, Promise<unknown>>()
function runtimeOf(load: () => Promise<unknown>): Promise<unknown> {
  let p = runtimes.get(load)
  if (!p) {
    const loading = Promise.resolve()
      .then(load)
      .catch((e: unknown) => {
        if (runtimes.get(load) === loading) runtimes.delete(load)
        throw e
      })
    p = loading
    runtimes.set(load, p)
  }
  return p
}

/** Forgets a loaded runtime, if it is still the one cached for `load`. */
function forgetRuntime(load: () => Promise<unknown>, rt: unknown) {
  const p = runtimes.get(load)
  if (p) void p.then((cur) => cur === rt && runtimes.get(load) === p && runtimes.delete(load), () => undefined)
}

/** Plays the stream in a video kept in the DOM but invisible: a detached or display:none video may
 *  stop producing frames (requestVideoFrameCallback) in Chrome. detach() removes it. */
export async function attachVideo(stream: MediaStream) {
  const video = document.createElement('video')
  video.muted = true
  video.playsInline = true
  video.setAttribute('aria-hidden', 'true')
  video.tabIndex = -1
  Object.assign(video.style, {
    position: 'fixed',
    left: '0',
    top: '0',
    width: '1px',
    height: '1px',
    opacity: '0',
    pointerEvents: 'none',
  })
  video.srcObject = stream
  document.body.appendChild(video)
  const detach = () => {
    video.pause()
    video.srcObject = null
    video.remove()
  }
  try {
    await video.play()
  } catch (e) {
    detach()
    throw e
  }
  return { video, detach }
}

function requestFrame(video: HTMLVideoElement, cb: () => void): () => void {
  if (typeof video.requestVideoFrameCallback === 'function') {
    const h = video.requestVideoFrameCallback(() => cb())
    return () => video.cancelVideoFrameCallback(h)
  }
  const h = requestAnimationFrame(() => cb())
  return () => cancelAnimationFrame(h)
}

const browserDeps: CameraDeps = {
  getUserMedia: (c) => {
    // Browsers only expose the camera API to secure contexts (HTTPS or localhost).
    if (!navigator.mediaDevices?.getUserMedia) return Promise.reject(new DOMException('no camera API', INSECURE))
    return navigator.mediaDevices.getUserMedia(c)
  },
  loadRuntime: loadBodyLandmarkers,
  loadTracker: borrowBody,
  attachVideo,
  requestFrame,
  now: () => performance.now(),
  cameraPermission: async () => {
    try {
      return (await navigator.permissions.query({ name: 'camera' as PermissionName })).state
    } catch {
      return null // no Permissions API, or 'camera' unknown to it (Firefox)
    }
  },
}

const VIDEO_ONLY: MediaStreamConstraints = {
  audio: false,
  video: { facingMode: 'user', width: { ideal: 640 }, height: { ideal: 480 }, frameRate: { ideal: 30 } },
}

const INSECURE = 'InsecureContextError'

const NO_STATS: TrackingStats = { fps: 0, delegate: null, msPerFrame: null, cameraFps: 0 }
/** A frame the tracker could not read: no body, no hands. */
const NOTHING: RawBody = { pose: null, world: null, hands: [] }

/** A refused camera: permission (the owner can allow it), an insecure page, or no usable camera. */
function failureStatus(e: unknown): CameraStatus {
  const name = e instanceof DOMException || e instanceof Error ? e.name : ''
  if (name === INSECURE) return 'insecure'
  return name === 'NotAllowedError' || name === 'SecurityError' ? 'permission-required' : 'unavailable'
}

// ---- the hook ---------------------------------------------------------------------------------

export interface StartOptions {
  /** Called once, when hand tracking is ready and the camera is about to be asked for. */
  onRequest?: () => void
}

interface Session {
  token: number
  stream?: MediaStream
  tracker?: CameraTracker
  detach?: () => void
  /** The playing (hidden) video, for a live view that draws it. */
  video?: HTMLVideoElement
  cancelFrame?: () => void
  watchdog?: ReturnType<typeof setInterval>
}

const release = (s: Session) => {
  s.cancelFrame?.()
  if (s.watchdog !== undefined) clearInterval(s.watchdog)
  s.detach?.()
  s.stream?.getTracks().forEach((t) => t.stop())
  try {
    s.tracker?.close()
  } catch {
    // a model that failed half way may throw on close: it is gone either way
  }
  s.cancelFrame = s.watchdog = s.detach = s.stream = s.tracker = s.video = undefined
}

export function useCameraGestures({
  onFrame,
  onReset,
  onBody,
  deps,
}: {
  onFrame: (frame: TrackedFrame) => void
  onReset: () => void
  /** Every frame's body and hands (empty ones from the watchdog included), for the moves. */
  onBody?: (frame: BodyFrame) => void
  /** Browser pieces to replace (tests). */
  deps?: Partial<CameraDeps>
}): {
  /** Opens a session (or joins the one starting); resolves with the status it ended up in. */
  start: (opts?: StartOptions) => Promise<CameraStatus>
  stop: () => void
  status: CameraStatus
  /** The status right now, for callers that cannot wait for a render. */
  current: () => CameraStatus
  /** The browser's camera permission state, or null when it cannot say. */
  permission: () => Promise<PermissionState | null>
  /** Tracking speed and delegate of the active session (0 and null otherwise). */
  stats: TrackingStats
  /** The active session's video, to draw on screen (never stored); null without one. */
  video: () => HTMLVideoElement | null
} {
  const [status, setStatusState] = useState<CameraStatus>('idle')
  const statusRef = useRef<CameraStatus>('idle')
  const session = useRef<Session | null>(null)
  const tokens = useRef(0)
  const inflight = useRef<Promise<CameraStatus> | null>(null)
  const requestCbs = useRef<(() => void)[]>([])
  const [stats, setStatsState] = useState<TrackingStats>(NO_STATS)
  const statsRef = useRef<TrackingStats>(NO_STATS)
  const cb = useRef({ onFrame, onReset, onBody, deps })
  useEffect(() => {
    cb.current = { onFrame, onReset, onBody, deps }
  })
  const d = useCallback((): CameraDeps => ({ ...browserDeps, ...cb.current.deps }), [])

  const setStatus = useCallback((s: CameraStatus) => {
    statusRef.current = s
    setStatusState(s)
  }, [])
  const setStats = useCallback((s: TrackingStats) => {
    statsRef.current = s
    setStatsState(s)
  }, [])

  /** Closes the session (if any) and invalidates everything still pending for it. */
  const close = useCallback((next: CameraStatus) => {
    tokens.current++
    inflight.current = null
    requestCbs.current = []
    const s = session.current
    session.current = null
    if (s) release(s)
    setStatus(next)
    setStats(NO_STATS)
    cb.current.onReset()
  }, [setStatus, setStats])

  const stop = useCallback(() => close('idle'), [close])

  const run = useCallback(
    (s: Session, video: HTMLVideoElement) => {
      const { requestFrame: next, now } = d()
      let busy = false
      let lastT = -Infinity
      let lastEmitted = -Infinity
      let lastResult = now()
      let lastStats = -Infinity
      const builder = createFrameBuilder()
      const meter = new RateMeter()
      const camMeter = new RateMeter()
      const live = () => session.current === s && s.token === tokens.current
      const showStats = (t: number) => {
        const fps = Math.round(meter.rate(t) ?? 0)
        const cameraFps = Math.round(camMeter.rate(t) ?? 0)
        const delegate = s.tracker?.delegate ?? null
        const ms = s.tracker?.msPerFrame
        const msPerFrame = ms === null || ms === undefined ? null : Math.round(ms)
        const cur = statsRef.current
        if (cur.fps === fps && cur.delegate === delegate && cur.msPerFrame === msPerFrame && cur.cameraFps === cameraFps) return
        if (cur.delegate === delegate && t - lastStats < STATS_MS) return
        lastStats = t
        setStats({ fps, delegate, msPerFrame, cameraFps })
      }
      const emit = (frame: TrackedFrame, body: BodyFrame) => {
        lastResult = frame.t
        lastEmitted = frame.t
        cb.current.onFrame(frame)
        cb.current.onBody?.(body)
      }
      const tick = () => {
        s.cancelFrame = undefined
        if (!live()) return
        s.cancelFrame = next(video, tick)
        camMeter.push(now())
        if (busy || !s.tracker) return // one inference at a time: this frame is dropped
        const t = Math.max(now(), lastT + 1)
        lastT = t
        busy = true
        let out: RawBody | Promise<RawBody>
        try {
          out = s.tracker.detect(video, t)
        } catch (e) {
          out = Promise.reject(e)
        }
        let ok = true
        void Promise.resolve(out)
          .catch((e: unknown) => {
            ok = false
            if (e instanceof TrackingLost && live()) close('tracker-failed') // both delegates gone
            return NOTHING
          })
          .then((result) => {
            busy = false
            if (!live()) return // a result from a closed session
            if (t <= lastEmitted) return // the watchdog already reported a later moment: stale
            const aspect = video.videoWidth && video.videoHeight ? video.videoWidth / video.videoHeight : 4 / 3
            // The #48 path: measureHand and assignHandIds on the tracker's hand landmarks.
            const { tracked, body } = builder.build(t, result, aspect)
            if (ok) meter.push(t) // a failed detection is no frame for the rate
            emit(tracked, body)
            showStats(t)
          })
      }
      s.cancelFrame = next(video, tick)
      s.watchdog = setInterval(() => {
        if (!live()) return
        const t = now()
        if (t - lastResult >= TRACKING_LOSS_MS) {
          builder.reset()
          emit({ t, hands: [] }, emptyBodyFrame(t))
          showStats(t)
        }
      }, WATCHDOG_MS)
      showStats(now())
    },
    [close, d, setStats],
  )

  const start = useCallback(
    (opts: StartOptions = {}): Promise<CameraStatus> => {
      const cur = statusRef.current
      if (cur === 'active') return Promise.resolve('active')
      if (inflight.current) {
        if (opts.onRequest) {
          if (cur === 'requesting') opts.onRequest()
          else requestCbs.current.push(opts.onRequest)
        }
        return inflight.current
      }
      const token = ++tokens.current
      const s: Session = { token }
      session.current = s
      requestCbs.current = opts.onRequest ? [opts.onRequest] : []
      setStatus('loading')
      const deps = d()
      const live = () => session.current === s && tokens.current === token
      const attempt = (async (): Promise<CameraStatus> => {
        // Hand tracking first: the camera is asked for only once tracking can start.
        const ready = runtimeOf(deps.loadRuntime).then((rt) =>
          deps.loadTracker(rt).catch((e: unknown) => {
            // A runtime that cannot lend a tracker (its tracking died) is asked for again next
            // time; the body tracker keeps its own page cache and says whether it can track.
            forgetRuntime(deps.loadRuntime, rt)
            throw e
          }),
        )
        let timer: ReturnType<typeof setTimeout> | undefined
        const slow = new Promise<'slow'>((r) => (timer = setTimeout(() => r('slow'), TRACKER_LOAD_MS)))
        let got: CameraTracker | 'slow'
        try {
          got = await Promise.race([ready, slow])
        } catch {
          clearTimeout(timer)
          if (!live()) return statusRef.current
          close('tracker-failed')
          return 'tracker-failed'
        }
        clearTimeout(timer)
        if (got === 'slow') {
          ready.then((t) => t.close(), () => undefined) // it may still come: free it
          if (!live()) return statusRef.current
          close('tracker-slow')
          return 'tracker-slow'
        }
        if (!live()) {
          got.close()
          return statusRef.current
        }
        s.tracker = got
        setStatus('requesting')
        const waiting = requestCbs.current
        requestCbs.current = []
        waiting.forEach((cb) => cb())
        let stream: MediaStream
        try {
          stream = await deps.getUserMedia(VIDEO_ONLY)
        } catch (e) {
          if (!live()) return statusRef.current
          const st = failureStatus(e)
          close(st)
          return st
        }
        if (!live()) {
          stream.getTracks().forEach((t) => t.stop()) // granted after stop or unmount: release it all
          return statusRef.current
        }
        s.stream = stream
        // Unplugged camera, permission revoked: the session ends as unavailable.
        for (const track of stream.getTracks()) {
          track.addEventListener('ended', () => {
            if (live()) close('unavailable')
          })
        }
        try {
          const { video, detach } = await deps.attachVideo(stream)
          if (!live()) {
            detach()
            return statusRef.current
          }
          s.detach = detach
          s.video = video
          run(s, video)
        } catch (e) {
          if (!live()) return statusRef.current
          // video.play() refused for want of a user gesture is a permission the owner can give
          const st = failureStatus(e)
          close(st)
          return st
        }
        inflight.current = null
        setStatus('active')
        return 'active'
      })()
      inflight.current = attempt
      return attempt
    },
    [close, d, run, setStatus],
  )

  useEffect(
    () => () => {
      tokens.current++
      const s = session.current
      session.current = null
      if (s) release(s)
    },
    [],
  )

  const current = useCallback(() => statusRef.current, [])
  const permission = useCallback(() => d().cameraPermission().catch(() => null), [d])
  const video = useCallback(() => session.current?.video ?? null, [])
  return { start, stop, status, current, permission, stats, video }
}
