import { useCallback, useEffect, useRef, useState } from 'react'
import { gesturesApi, type GestureCommand, type GestureSession, type GestureStatus } from '../api/client'
import { createGestureRecognizer, type GestureAction } from '../gestures/recognizer'
import { createMoveController, type MoveAction, type MoveController, type MoveOutcome } from '../moves/controller'
import { loadMoveSet } from '../moves/load'
import { createMoveMatcher, MATCH_MARGIN, type MoveMatcher } from '../moves/matcher'
import { stepWorkflow, switchWorkflow } from './workflowActions'
import {
  PROMPT_ACK_MS,
  useCameraGestures,
  type CameraDeps,
  type CameraStatus,
  type TrackedFrame,
} from '../gestures/useCameraGestures'
import type { BodyFrame } from '../moves/bodyTracker'
import { usePhone } from './phone/usePhone'
import { useGestureSession } from '../store/gestureSession'

const NO_MOVES = 'Gestures stopped: set Pause and Resume in Settings → Moves'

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

/** How often the chip's closest-move line refreshes, ms. */
const NEAR_MS = 250

/** The functions a #48 pinch can stand in for; the ones with a linked move are told to the canvas. */
const PINCH_FUNCTIONS = ['select', 'open', 'pan', 'start_drag', 'zoom']

/** What the session does with what the camera sees: off (no camera), learning the owner's moves,
 *  or moves (the controller decides what acts). Without Pause and Resume moves there is no session. */
type Phase = 'off' | 'training' | 'moves'

interface Scope {
  /** The workflow the session is polled under; a move-made workflow change moves it. */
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
  onMoves,
  camera,
}: {
  slug: string
  bounds: CanvasBounds | null
  /** The canvas shown inside the workflow (a box path, say): a change ends any gesture, camera stays on. */
  canvasKey?: string
  onActions: (actions: GestureAction[]) => void
  /** The body moves' canvas actions (a pinch's actions among them) once the moves are learned;
   *  what came of them goes back to the controller (a focus that hit nothing, a drag that ended). */
  onMoves?: (actions: MoveAction[]) => MoveOutcome | void
  /** Browser pieces to replace (tests). */
  camera?: Partial<CameraDeps>
}) {
  const { phone } = usePhone()
  const fine = useFinePointer()
  const desktop = !phone && fine
  const [visible, setVisible] = useState(() => document.visibilityState !== 'hidden')
  const [cursors, setCursors] = useState<Record<string, Cursor>>({})
  /** The moves' pointer (the index fingertip) in pixels within the bounds; null with no hand. */
  const [pointer, setPointer] = useState<{ x: number; y: number } | null>(null)
  const [prompting, setPrompting] = useState(false)
  const [notice, setNotice] = useState('')
  const recognizer = useRef(createGestureRecognizer())
  const scopeRef = useRef<Scope | null>(null)
  const [phase, setPhaseState] = useState<Phase>('off')
  const [paused, setPaused] = useState(true)
  const phaseRef = useRef<Phase>('off')
  const brain = useRef<{ matcher: MoveMatcher; controller: MoveController; linked: string[]; names: Record<string, string> } | null>(null)
  /** The closest move and its distance over its limit, for the chip (refreshed every NEAR_MS). */
  const [near, setNear] = useState<{ name: string; ratio: number; next: { name: string; ratio: number } | null } | null>(null)
  const nearAt = useRef(-Infinity)
  /** Bumped whenever a camera session closes: a training run of an older one drops its result. */
  const sessionToken = useRef(0)
  const pinches = useRef<GestureAction[]>([])
  const latest = useRef({ bounds, onActions, onMoves, camera })
  useEffect(() => {
    latest.current = { bounds, onActions, onMoves, camera }
  })
  const setPhase = useCallback((p: Phase) => {
    phaseRef.current = p
    setPhaseState(p)
  }, [])

  // A move-made workflow change keeps the session: the slug it is heading to, and a session id that
  // only changes when the slug changes any other way.
  const carrying = useRef<string | null>(null)
  const scopeSeen = useRef({ slug, id: 0 })
  if (scopeSeen.current.slug !== slug) {
    scopeSeen.current = { slug, id: carrying.current === slug ? scopeSeen.current.id : scopeSeen.current.id + 1 }
  }
  const scopeId = scopeSeen.current.id
  const slugNow = useRef(slug)
  useEffect(() => {
    slugNow.current = slug
    const scope = scopeRef.current
    if (!scope || scope.slug === slug || carrying.current !== slug) return
    gesturesApi.disconnect(scope.slug, scope.tab)
    scope.slug = slug
    carrying.current = null
  }, [slug])

  const showCursors = useCallback((actions: GestureAction[]) => {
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
  }, [])

  /** Gives the canvas its move actions and tells the controller what came of them. */
  const toCanvas = useCallback((acts: MoveAction[]) => {
    const said = latest.current.onMoves?.(acts)
    if (said) brain.current?.controller.canvasSaid(said)
  }, [])

  const deliver = useCallback(
    (actions: GestureAction[]) => {
      if (!actions.length) return
      showCursors(actions)
      // Once the moves are learned the canvas hears everything as moves (the pinch among them).
      if (phaseRef.current === 'moves' && latest.current.onMoves)
        toCanvas([{ type: 'pinch', actions, linked: brain.current?.linked ?? [] }])
      else latest.current.onActions(actions)
    },
    [showCursors, toCanvas],
  )

  // The moves that go to the canvas; the session's own (workflow, stop) are done here.
  const stopHereRef = useRef<() => void>(() => undefined)
  const changing = useRef(false)
  const changeWorkflow = useCallback(async (step: 1 | -1) => {
    const scope = scopeRef.current
    if (!scope || changing.current) return
    changing.current = true
    try {
      const next = await stepWorkflow(scope.slug, step)
      if (!next || scopeRef.current !== scope) return // at either end nothing happens
      carrying.current = next
      const opened = await switchWorkflow(next)
      if (!opened || scopeRef.current !== scope) carrying.current = null // nothing opened, or the session is gone
    } catch {
      carrying.current = null
    } finally {
      changing.current = false
    }
  }, [])
  const perform = useCallback(
    (acts: MoveAction[]) => {
      if (!acts.length) return
      // In moves mode the one cursor is the pointer; the pinch's own cursors are not drawn.
      for (const a of acts) {
        if (a.type !== 'pointer') continue
        const b = latest.current.bounds
        setPointer(a.at && b ? { x: a.at.x * b.width, y: a.at.y * b.height } : null)
      }
      const canvas = acts.filter((a) => a.type !== 'workflow' && a.type !== 'stopGestures')
      if (canvas.length) toCanvas(canvas)
      for (const a of acts) {
        if (a.type === 'workflow') void changeWorkflow(a.step)
        else if (a.type === 'stopGestures') stopHereRef.current()
      }
    },
    [changeWorkflow, toCanvas],
  )

  const onBody = useCallback(
    (f: BodyFrame) => {
      const b = brain.current
      const pinch = pinches.current
      pinches.current = []
      if (phaseRef.current !== 'moves' || !b) return
      const acts = b.controller.update(f, b.matcher.update(f, b.controller.allowed()), pinch)
      // A pause ends the hands' pinch as well: the recognizer starts over (the pointer stays).
      if (acts.some((a) => a.type === 'pause')) acts.push({ type: 'pinch', actions: recognizer.current.reset(), linked: b.linked })
      perform(acts)
      setPaused(b.controller.paused())
      if (f.t - nearAt.current >= NEAR_MS) {
        nearAt.current = f.t
        const n = b.matcher.nearest?.()
        const named = (x: { moveId: string; ratio: number }) => ({ name: b.names[x.moveId] ?? x.moveId, ratio: Math.round(x.ratio * 10) / 10 })
        const next = n ? { ...named(n), next: n.next ? named(n.next) : null } : null
        setNear((cur) => (JSON.stringify(cur) === JSON.stringify(next) ? cur : next))
      }
    },
    [perform],
  )

  const onFrame = useCallback(
    (f: TrackedFrame) => {
      const b = latest.current.bounds
      const hands = b ? f.hands.map((h) => ({ id: h.id, x: h.x * b.width, y: h.y * b.height, pinch: h.pinch })) : []
      const phaseNow = phaseRef.current
      if (phaseNow === 'training') return // nothing acts until the moves are learned
      const actions = recognizer.current.update({ t: f.t, hands })
      if (phaseNow === 'moves') {
        pinches.current.push(...actions) // the controller gets them with this frame's body
        return
      }
      deliver(actions)
    },
    [deliver],
  )
  const onReset = useCallback(() => {
    const b = brain.current
    brain.current = null
    sessionToken.current += 1
    pinches.current = []
    if (b) perform(b.controller.reset())
    deliver(recognizer.current.reset())
    setCursors({})
    setPointer(null)
    setPhase('off')
    setPaused(true)
  }, [deliver, perform, setPhase])

  const { start, stop, status, current, permission, stats } = useCameraGestures({ onFrame, onBody, onReset, deps: camera })

  // The camera is up: learn the owner's desktop moves (the session starts paused anyway). Without
  // them, or without Pause and Resume, nothing could resume it: the session ends, never running as
  // pinch gestures alone.
  const noMoves = useCallback(() => {
    stopHereRef.current()
    setNotice(NO_MOVES)
  }, [])
  // The Moves tab reads these: whether the camera is in use and the last session's speed.
  useEffect(() => {
    useGestureSession.setState({ on: status === 'requesting' || status === 'loading' || status === 'active' })
  }, [status])
  useEffect(() => {
    if (stats.delegate) useGestureSession.setState({ last: stats })
  }, [stats])
  useEffect(() => () => useGestureSession.setState({ on: false }), [])
  useEffect(() => {
    if (status !== 'active') return
    const token = sessionToken.current
    const stale = () => token !== sessionToken.current
    let dead = false
    setPhase('training')
    const learn = async () => {
      let moves: Awaited<ReturnType<typeof loadMoveSet>>
      try {
        moves = await loadMoveSet()
      } catch {
        return void (dead || stale() || noMoves())
      }
      if (dead || stale()) return
      if (!moves.links.pause || !moves.links.resume) return noMoves()
      // after paint (a frame, then a task), so "Learning your moves…" shows before the work, as
      // the Moves tab does
      await new Promise((r) => requestAnimationFrame(() => setTimeout(r, 0)))
      if (dead || stale()) return
      const matcher = createMoveMatcher(moves.moves, moves.idle)
      brain.current = {
        matcher,
        controller: createMoveController(moves.links, { stillHeld: (id, f) => matcher.stillHeld(id, f) }),
        linked: PINCH_FUNCTIONS.filter((fn) => moves.links[fn] !== undefined),
        names: moves.names ?? {},
      }
      pinches.current = []
      setNear(null)
      setPaused(true)
      setPhase('moves')
    }
    void learn()
    return () => {
      dead = true
    }
  }, [status, setPhase, noMoves])

  const seenKey = useRef(canvasKey)
  useEffect(() => {
    if (seenKey.current === canvasKey) return
    seenKey.current = canvasKey
    deliver(recognizer.current.reset())
    setCursors({})
    setPointer(null)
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
      gesturesApi.ack(scope.slug, tab, id, st).then(
        () => {
          if (!dead) lastContact = now()
        },
        () => undefined, // the same id comes back on the next poll and is acked again
      )
    }
    const scope: Scope = { slug: slugNow.current, tab, lastId: null, lastAction: null, lastStatus: null, ack }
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
        // Pause or Resume was unlinked in Settings: say why the camera went off
        if (cmd.reason === 'unready') setNotice(NO_MOVES)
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
      const polled = scope.slug
      const one = new AbortController()
      const onAbort = () => one.abort()
      abort.signal.addEventListener('abort', onAbort)
      const giveUp = setTimeout(() => one.abort(), POLL_TIMEOUT_MS)
      try {
        const { command } = await gesturesApi.poll(polled, tab, sessionOf(current()), one.signal)
        if (dead) return
        lastContact = now()
        if (command && polled === scope.slug) void handle(command) // not an old workflow's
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
      gesturesApi.disconnect(scope.slug, tab, true)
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
      gesturesApi.disconnect(scope.slug, tab)
    }
  }, [scopeId, desktop, visible, start, stop, current, permission])

  // The camera ended by itself (unplugged, permission revoked) or the tracker died mid-session: tell
  // the backend the session is over.
  useEffect(() => {
    const scope = scopeRef.current
    if ((status !== 'unavailable' && status !== 'tracker-failed') || !scope?.lastId || scope.lastStatus !== 'active') return
    scope.ack(scope.lastId, status === 'unavailable' ? 'unavailable' : 'tracking_failed')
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
  useEffect(() => {
    stopHereRef.current = stopHere
  })
  // The desktop's own on switch, in Stop's place: no phone command, so nothing to answer; the
  // polls tell the backend the camera is on, so a spoken stop still reaches this tab.
  const startHere = () => {
    setNotice('')
    void start()
  }
  const startButton = (
    <button type="button" onClick={startHere}>
      Start gestures
    </button>
  )
  const stopButton = (
    <button type="button" onClick={stopHere}>
      Stop
    </button>
  )

  if (!desktop) return null

  // what the running and the paused chips both say about the tracking
  const rate = [stats.delegate, stats.fps > 0 ? `${stats.fps} fps` : null, stats.msPerFrame !== null ? `${stats.msPerFrame} ms` : null]
  const chipText = (head: string) => [head, ...rate].filter(Boolean).join(' · ')
  // how close the body came to a move: under 1× is a match, so a miss shows how far off it was
  const nearChip = near && (
    <span className="gesture-near">
      {`closest: ${near.name} ${near.ratio.toFixed(1)}× its limit`}
      {near.next && ` · next: ${near.next.name} ${near.next.ratio.toFixed(1)}× (a move needs to be under 1.0× and ${MATCH_MARGIN}× of the next)`}
    </span>
  )
  const chip =
    status === 'active' && phase === 'training' ? (
      <>
        <span>Learning your moves…</span>
        {stopButton}
      </>
    ) : status === 'active' && phase === 'moves' && paused ? (
      <>
        <span>{chipText('Paused — do your Resume move')}</span>
        {nearChip}
        {stopButton}
      </>
    ) : status === 'active' ? (
      <>
        <span>{chipText('Gestures on')}</span>
        {nearChip}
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
      <>
        <span>{notice}</span>
        {startButton}
      </>
    ) : status === 'idle' ? (
      startButton
    ) : null

  const hands = Object.entries(cursors)
  if (!chip && !hands.length && !pointer) return null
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
      {pointer && <div className="gesture-cursor" style={{ transform: `translate(${pointer.x}px, ${pointer.y}px)` }} aria-hidden="true" />}
    </div>
  )
}
