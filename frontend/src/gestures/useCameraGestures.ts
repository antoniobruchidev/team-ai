/**
 * The desktop webcam and the local hand tracker, for CanvasGestures.
 *
 * Everything stays in the browser: frames go from the camera to MediaPipe's Hand Landmarker
 * (served from this origin, CPU delegate) and only hand positions come out. Each start() opens a
 * session: it loads hand tracking first (the runtime once per page, then a tracker) and only then
 * asks for the camera, so the camera light never comes on for a tracker that cannot run. A tracker
 * not ready within TRACKER_LOAD_MS ends that start ('tracker-slow'; the load goes on in the
 * background for the next start), one that fails ends it as 'tracker-failed'. stop(), a failed
 * start and unmount close the session. Anything that resolves for a closed session
 * (a late permission, a late model load, a late inference) is released and ignored, so a camera
 * permission granted after "stop gestures" still has every one of its tracks stopped.
 *
 * Output: onFrame gets one TrackedFrame per processed video frame (zero hands included), with hand
 * ids kept by nearest neighbour, x already mirrored once, and both axes normalized to 0..1 of the
 * usable camera area. No smoothing here: the recognizer smooths. A watchdog sends an empty frame
 * when no tracker result has arrived for TRACKING_LOSS_MS. onReset is called whenever the session
 * closes, so the caller can reset its recognizer.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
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

/** One hand as the tracker reports it: 21 landmarks in normalized image coordinates (unmirrored). */
export interface TrackerHand {
  landmarks: { x: number; y: number }[]
}

export interface HandTracker {
  /** One inference on the current video frame; `t` is a strictly increasing ms timestamp. */
  detect(video: HTMLVideoElement, t: number): TrackerHand[] | Promise<TrackerHand[]>
  /** Frees the model. */
  close(): void
}

/** A hand in a tracked frame: id by spatial continuity, mirrored, 0..1 of the usable camera area. */
export interface TrackedHand {
  id: string
  x: number
  y: number
  /** Thumb-tip to index-tip distance over palm size. */
  pinch: number
}

export interface TrackedFrame {
  t: number
  hands: TrackedHand[]
}

/** What the hook needs from the browser; tests inject fakes. */
export interface CameraDeps {
  getUserMedia: (c: MediaStreamConstraints) => Promise<MediaStream>
  /** Loads the tracking runtime (WASM, model). Called once per page for each loader function and
   *  cached; a failed load is tried again on the next start. */
  loadRuntime: () => Promise<unknown>
  /** A tracker for one session, from the loaded runtime. */
  loadTracker: (runtime: unknown) => Promise<HandTracker>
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
/** The outer fraction of the camera image on each side that maps outside the canvas. */
export const CAMERA_MARGIN = 0.1
const WATCHDOG_MS = 50

export const MODEL_URL = '/assets/gestures/hand_landmarker.task'
export const WASM_URL = '/assets/gestures/wasm'

// Landmark indices (MediaPipe hand model).
const WRIST = 0
const THUMB_TIP = 4
const INDEX_TIP = 8
const MIDDLE_MCP = 9

const clamp01 = (v: number) => Math.min(1, Math.max(0, v))

/** The pointer (between thumb and index tips, mirrored once) and the pinch ratio of one hand. */
export function measureHand(h: TrackerHand, aspect: number): { x: number; y: number; pinch: number } | null {
  const lm = h.landmarks
  if (lm.length <= MIDDLE_MCP) return null
  const d = (a: { x: number; y: number }, b: { x: number; y: number }) => Math.hypot((a.x - b.x) * aspect, a.y - b.y)
  const palm = d(lm[WRIST], lm[MIDDLE_MCP])
  if (!(palm > 0)) return null
  const px = (lm[THUMB_TIP].x + lm[INDEX_TIP].x) / 2
  const py = (lm[THUMB_TIP].y + lm[INDEX_TIP].y) / 2
  const span = 1 - 2 * CAMERA_MARGIN
  return {
    x: clamp01((1 - px - CAMERA_MARGIN) / span),
    y: clamp01((py - CAMERA_MARGIN) / span),
    pinch: d(lm[THUMB_TIP], lm[INDEX_TIP]) / palm,
  }
}

/**
 * Gives each hand the id of the nearest hand in the previous frame (closest pairs first), and a
 * fresh id when there is none left. Never uses handedness or result order.
 */
export function assignHandIds<T extends { x: number; y: number }>(
  prev: readonly { id: string; x: number; y: number }[],
  hands: readonly T[],
  nextId: () => string,
): (T & { id: string })[] {
  const pairs: { i: number; j: number; d: number }[] = []
  hands.forEach((h, i) => prev.forEach((p, j) => pairs.push({ i, j, d: Math.hypot(h.x - p.x, h.y - p.y) })))
  pairs.sort((a, b) => a.d - b.d)
  const ids: (string | undefined)[] = hands.map(() => undefined)
  const used = new Set<number>()
  for (const { i, j } of pairs) {
    if (ids[i] !== undefined || used.has(j)) continue
    ids[i] = prev[j].id
    used.add(j)
  }
  return hands.map((h, i) => ({ ...h, id: ids[i] ?? nextId() }))
}

// ---- browser defaults -------------------------------------------------------------------------

type Landmarker = import('@mediapipe/tasks-vision').HandLandmarker

/**
 * The page's one Hand Landmarker. Every HandLandmarker.createFromOptions appends MediaPipe's WASM
 * loader <script> to the page and compiles a fresh module, so the landmarker is made once and kept
 * for the page's life; a session only borrows it (its close() frees nothing), and the camera is
 * still released on every stop. detectForVideo timestamps keep increasing across sessions: they
 * come from performance.now().
 */
async function loadMediaPipe(): Promise<Landmarker> {
  const { FilesetResolver, HandLandmarker } = await import('@mediapipe/tasks-vision')
  const fileset = await FilesetResolver.forVisionTasks(WASM_URL)
  return HandLandmarker.createFromOptions(fileset, {
    baseOptions: { modelAssetPath: MODEL_URL, delegate: 'CPU' },
    runningMode: 'VIDEO',
    numHands: 2,
  })
}

async function borrowLandmarker(runtime: unknown): Promise<HandTracker> {
  const marker = runtime as Landmarker
  return {
    detect: (video, t) => marker.detectForVideo(video, t).landmarks.map((landmarks) => ({ landmarks })),
    close: () => undefined,
  }
}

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
  loadRuntime: loadMediaPipe,
  loadTracker: borrowLandmarker,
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
  tracker?: HandTracker
  detach?: () => void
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
  s.cancelFrame = s.watchdog = s.detach = s.stream = s.tracker = undefined
}

export function useCameraGestures({
  onFrame,
  onReset,
  deps,
}: {
  onFrame: (frame: TrackedFrame) => void
  onReset: () => void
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
} {
  const [status, setStatusState] = useState<CameraStatus>('idle')
  const statusRef = useRef<CameraStatus>('idle')
  const session = useRef<Session | null>(null)
  const tokens = useRef(0)
  const inflight = useRef<Promise<CameraStatus> | null>(null)
  const requestCbs = useRef<(() => void)[]>([])
  const cb = useRef({ onFrame, onReset, deps })
  useEffect(() => {
    cb.current = { onFrame, onReset, deps }
  })
  const d = useCallback((): CameraDeps => ({ ...browserDeps, ...cb.current.deps }), [])

  const setStatus = useCallback((s: CameraStatus) => {
    statusRef.current = s
    setStatusState(s)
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
    cb.current.onReset()
  }, [setStatus])

  const stop = useCallback(() => close('idle'), [close])

  const run = useCallback(
    (s: Session, video: HTMLVideoElement) => {
      const { requestFrame: next, now } = d()
      let busy = false
      let lastT = -Infinity
      let lastEmitted = -Infinity
      let lastResult = now()
      let prev: TrackedHand[] = []
      let ids = 0
      const live = () => session.current === s && s.token === tokens.current
      const emit = (frame: TrackedFrame) => {
        lastResult = frame.t
        lastEmitted = frame.t
        cb.current.onFrame(frame)
      }
      const tick = () => {
        s.cancelFrame = undefined
        if (!live()) return
        s.cancelFrame = next(video, tick)
        if (busy || !s.tracker) return // one inference at a time: this frame is dropped
        const t = Math.max(now(), lastT + 1)
        lastT = t
        busy = true
        let out: TrackerHand[] | Promise<TrackerHand[]>
        try {
          out = s.tracker.detect(video, t)
        } catch {
          out = []
        }
        void Promise.resolve(out)
          .catch(() => [] as TrackerHand[])
          .then((result) => {
            busy = false
            if (!live()) return // a result from a closed session
            if (t <= lastEmitted) return // the watchdog already reported a later moment: stale
            const aspect = video.videoWidth && video.videoHeight ? video.videoWidth / video.videoHeight : 4 / 3
            const measured = result.flatMap((h) => measureHand(h, aspect) ?? [])
            prev = assignHandIds(prev, measured, () => `h${++ids}`)
            emit({ t, hands: prev })
          })
      }
      s.cancelFrame = next(video, tick)
      s.watchdog = setInterval(() => {
        if (!live()) return
        const t = now()
        if (t - lastResult >= TRACKING_LOSS_MS) {
          prev = []
          emit({ t, hands: [] })
        }
      }, WATCHDOG_MS)
    },
    [d],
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
        const ready = runtimeOf(deps.loadRuntime).then((rt) => deps.loadTracker(rt))
        let timer: ReturnType<typeof setTimeout> | undefined
        const slow = new Promise<'slow'>((r) => (timer = setTimeout(() => r('slow'), TRACKER_LOAD_MS)))
        let got: HandTracker | 'slow'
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
  return { start, stop, status, current, permission }
}
