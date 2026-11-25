import { useCallback, useEffect, useRef, useState } from 'react'
import { gesturesApi, type GestureCommand, type GestureSession, type GestureStatus } from '../api/client'
import { createGestureRecognizer, type GestureAction } from '../gestures/recognizer'
import {
  PROMPT_ACK_MS,
  useCameraGestures,
  type CameraDeps,
  type CameraStatus,
  type TrackedFrame,
} from '../gestures/useCameraGestures'
import { usePhone } from './phone/usePhone'

/** How often the tab polls for commands (one request in flight at a time). */
export const POLL_MS = 1000
/** A poll that has not answered by then is abandoned; the next one follows. */
const POLL_TIMEOUT_MS = 4000
/** The backend's presence lease: without contact for longer, the camera goes off. */
export const LEASE_MS = 5000

/** The canvas area in viewport CSS pixels; actions come back relative to its top left. */
export interface CanvasBounds {
  left: number
  top: number
  width: number
  height: number
}

type Cursor = { x: number; y: number; pinched: boolean }

/** A random tab id: a UUID, or (where randomUUID is missing) 18 random bytes as base64url. */
const newTabId = () => {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  const bytes = crypto.getRandomValues(new Uint8Array(18))
  return btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_')
}

const FINE_POINTER = '(pointer: fine)'
/** A mouse or trackpad: a phone or tablet held sideways is wide enough but is not a desktop. */
const finePointer = () => typeof window.matchMedia !== 'function' || window.matchMedia(FINE_POINTER).matches

function useFinePointer(): boolean {
  const [fine, setFine] = useState(finePointer)
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return
    const mq = window.matchMedia(FINE_POINTER)
    const onChange = () => setFine(mq.matches)
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [])
  return fine
}

const sessionOf = (s: CameraStatus): GestureSession =>
  s === 'active' ? 'active' : s === 'requesting' || s === 'loading' || s === 'permission-required' ? 'starting' : 'idle'

const ackOf = (s: CameraStatus): GestureStatus | null =>
  s === 'active'
    ? 'active'
    : s === 'permission-required'
      ? 'permission_required'
      : s === 'unavailable' || s === 'insecure'
        ? 'unavailable'
        : s === 'tracker-failed'
          ? 'tracking_failed'
          : s === 'tracker-slow'
            ? 'tracking_slow'
            : null

interface Scope {
  slug: string
  tab: string
  /** The last command handled, and the answer already sent for it (null while it is in progress). */
  lastId: string | null
  lastAction: GestureCommand['action'] | null
  lastStatus: GestureStatus | null
  ack: (id: string, status: GestureStatus) => void
}

/**
 * The desktop canvas's gesture controller: polls for the phone's "start/stop gestures" commands,
 * runs the local camera and recognizer, answers the phone, and draws the hand cursors. Mount one
 * for the visible desktop canvas; it does nothing in the phone layout. Gesture actions go to
 * `onActions`, positions relative to `bounds`.
 */
export default function CanvasGestures({
  slug,
  bounds,
  canvasKey,
  onActions,
  camera,
}: {
  slug: string
  bounds: CanvasBounds | null
  /** The canvas shown inside the workflow (a box path, say): a change ends any gesture, camera stays on. */
  canvasKey?: string
  onActions: (actions: GestureAction[]) => void
  /** Browser pieces to replace (tests). */
  camera?: Partial<CameraDeps>
}) {
  const { phone } = usePhone()
  const fine = useFinePointer()
  const desktop = !phone && fine
  const [visible, setVisible] = useState(() => document.visibilityState !== 'hidden')
  const [cursors, setCursors] = useState<Record<string, Cursor>>({})
  const [prompting, setPrompting] = useState(false)
  const [notice, setNotice] = useState('')
  const recognizer = useRef(createGestureRecognizer())
  const scopeRef = useRef<Scope | null>(null)
  const latest = useRef({ bounds, onActions, camera })
  useEffect(() => {
    latest.current = { bounds, onActions, camera }
  })

  const deliver = useCallback((actions: GestureAction[]) => {
    if (!actions.length) return
    setCursors((prev) => {
      let next = prev
      for (const a of actions) {
        if (a.type === 'cursor') next = { ...next, [a.hand]: { x: a.x, y: a.y, pinched: a.pinched } }
        else if (a.type === 'cursorLost' && a.hand in next) {
          next = { ...next }
          delete next[a.hand]
        }
      }
      return next
    })
    latest.current.onActions(actions)
  }, [])

  const onFrame = useCallback(
    (f: TrackedFrame) => {
      const b = latest.current.bounds
      const hands = b ? f.hands.map((h) => ({ id: h.id, x: h.x * b.width, y: h.y * b.height, pinch: h.pinch })) : []
      deliver(recognizer.current.update({ t: f.t, hands }))
    },
    [deliver],
  )
  const onReset = useCallback(() => {
    deliver(recognizer.current.reset())
    setCursors({})
  }, [deliver])

  const { start, stop, status, current, permission, stats } = useCameraGestures({ onFrame, onReset, deps: camera })

  const seenKey = useRef(canvasKey)
  useEffect(() => {
    if (seenKey.current === canvasKey) return
    seenKey.current = canvasKey
    deliver(recognizer.current.reset())
    setCursors({})
  }, [canvasKey, deliver])

  useEffect(() => {
    const onVis = () => setVisible(document.visibilityState !== 'hidden')
    document.addEventListener('visibilitychange', onVis)
    return () => document.removeEventListener('visibilitychange', onVis)
  }, [])

  // One scope per workflow, visible tab and desktop layout: a fresh tab id, its own polls and leases.
  useEffect(() => {
    if (!desktop || !visible) return
    const now = latest.current.camera?.now ?? (() => performance.now())
    const tab = newTabId()
    const abort = new AbortController()
    let dead = false
    let timer: ReturnType<typeof setTimeout> | undefined
    let lastContact = now()

    const ack = (id: string, st: GestureStatus) => {
      if (dead) return
      scope.lastId = id
      scope.lastStatus = st
      gesturesApi.ack(slug, tab, id, st).then(
        () => {
          if (!dead) lastContact = now()
        },
        () => undefined, // the same id comes back on the next poll and is acked again
      )
    }
    const scope: Scope = { slug, tab, lastId: null, lastAction: null, lastStatus: null, ack }
    scopeRef.current = scope

    const handle = async (cmd: GestureCommand) => {
      if (cmd.id === scope.lastId) {
        if (scope.lastStatus) ack(cmd.id, scope.lastStatus) // a repeat: answer again, never restart
        return // still starting: its answer follows
      }
      scope.lastId = cmd.id
      scope.lastAction = cmd.action
      scope.lastStatus = null
      setNotice('')
      if (cmd.action === 'stop') {
        stop()
        setPrompting(false)
        ack(cmd.id, 'stopped')
        return
      }
      // A browser prompt can stay open for long: tell the phone now, keep waiting for the owner.
      // Once tracking is loaded and the camera is asked for, the permission query says whether a
      // prompt is showing; when it cannot say, a camera request still unanswered after
      // PROMPT_ACK_MS is taken for one.
      const askPhone = () => {
        if (dead || scope.lastId !== cmd.id || scope.lastStatus !== null || current() !== 'requesting') return
        setPrompting(true)
        ack(cmd.id, 'permission_required')
      }
      let early: ReturnType<typeof setTimeout> | undefined
      const pending = start({
        onRequest: () =>
          void permission().then((state) => {
            if (state === 'prompt') askPhone()
            else if (state === null) early = setTimeout(askPhone, PROMPT_ACK_MS)
          }),
      })
      const st = await pending
      clearTimeout(early)
      if (dead || scope.lastId !== cmd.id) return // a newer command or another scope took over
      setPrompting(false)
      const answer = ackOf(st)
      if (answer && answer !== scope.lastStatus) ack(cmd.id, answer)
    }

    const leaseLost = () => {
      if (sessionOf(current()) === 'idle' || now() - lastContact <= LEASE_MS) return
      stop()
      setPrompting(false)
      setNotice('Lost contact with TeamAI: gestures stopped')
    }

    const loop = async () => {
      if (dead) return
      const one = new AbortController()
      const onAbort = () => one.abort()
      abort.signal.addEventListener('abort', onAbort)
      const giveUp = setTimeout(() => one.abort(), POLL_TIMEOUT_MS)
      try {
        const { command } = await gesturesApi.poll(slug, tab, sessionOf(current()), one.signal)
        if (dead) return
        lastContact = now()
        if (command) void handle(command)
      } catch {
        if (dead) return
        leaseLost()
      } finally {
        clearTimeout(giveUp)
        abort.signal.removeEventListener('abort', onAbort)
      }
      if (!dead) timer = setTimeout(() => void loop(), POLL_MS)
    }
    void loop()
    const leaseTimer = setInterval(leaseLost, POLL_MS)

    const onLeave = () => {
      stop()
      gesturesApi.disconnect(slug, tab, true)
    }
    window.addEventListener('pagehide', onLeave)

    return () => {
      dead = true
      abort.abort()
      clearTimeout(timer)
      clearInterval(leaseTimer)
      window.removeEventListener('pagehide', onLeave)
      if (scopeRef.current === scope) scopeRef.current = null
      stop()
      setPrompting(false)
      gesturesApi.disconnect(slug, tab)
    }
  }, [slug, desktop, visible, start, stop, current, permission])

  // The camera ended by itself (unplugged, permission revoked): tell the backend the session is over.
  useEffect(() => {
    const scope = scopeRef.current
    if (status !== 'unavailable' || !scope?.lastId || scope.lastStatus !== 'active') return
    scope.ack(scope.lastId, 'unavailable')
  }, [status])

  const enable = async () => {
    const scope = scopeRef.current
    setNotice('')
    const st = await start()
    if (!scope || scopeRef.current !== scope || !scope.lastId) return
    const answer = ackOf(st)
    if (answer && answer !== scope.lastStatus) scope.ack(scope.lastId, answer)
  }

  // The desktop's own off switch: the phone may be gone, and the camera is on this computer.
  const stopHere = () => {
    const scope = scopeRef.current
    stop()
    setPrompting(false)
    setNotice('')
    if (scope && scopeRef.current === scope && scope.lastId && scope.lastAction === 'start' && scope.lastStatus !== 'stopped')
      scope.ack(scope.lastId, 'stopped')
  }
  const stopButton = (
    <button type="button" onClick={stopHere}>
      Stop
    </button>
  )

  if (!desktop) return null

  const chip =
    status === 'active' ? (
      <>
        <span>{[
            'Gestures on',
            stats.delegate,
            stats.fps > 0 ? `${stats.fps} fps` : null,
            stats.msPerFrame !== null ? `${stats.msPerFrame} ms` : null,
          ]
            .filter(Boolean)
            .join(' · ')}</span>
        {stopButton}
      </>
    ) : status === 'requesting' ? (
      <>
        <span>{prompting ? "Allow the camera in the browser's prompt to start gestures" : 'Starting the camera…'}</span>
        {stopButton}
      </>
    ) : status === 'loading' ? (
      <>
        <span>Loading body and hand tracking…</span>
        {stopButton}
      </>
    ) : status === 'tracker-failed' ? (
      <span>Hand tracking could not load: reload the page and say “start gestures” again</span>
    ) : status === 'tracker-slow' ? (
      <span>Hand tracking is taking long to load: say “start gestures” again in a moment</span>
    ) : status === 'permission-required' ? (
      <>
        <span>Camera blocked: allow it for this site, then</span>
        <button type="button" onClick={() => void enable()}>
          Enable camera
        </button>
      </>
    ) : status === 'insecure' ? (
      <span>The camera needs HTTPS or localhost</span>
    ) : status === 'unavailable' ? (
      <span>Camera unavailable: check that a camera is connected and not in use</span>
    ) : notice ? (
      <span>{notice}</span>
    ) : null

  const hands = Object.entries(cursors)
  if (!chip && !hands.length) return null
  return (
    <div
      className="gesture-layer"
      style={bounds ? { left: bounds.left, top: bounds.top, width: bounds.width, height: bounds.height } : undefined}
      aria-live="polite"
    >
      {chip && <div className={`gesture-status gesture-${status}`}>{chip}</div>}
      {hands.map(([id, c]) => (
        <div
          key={id}
          className={c.pinched ? 'gesture-cursor pinched' : 'gesture-cursor'}
          style={{ transform: `translate(${c.x}px, ${c.y}px)` }}
          aria-hidden="true"
        />
      ))}
    </div>
  )
}
