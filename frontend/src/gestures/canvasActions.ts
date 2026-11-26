/**
 * Applies the recognizer's gesture actions to the canvas on screen.
 *
 * The desktop root canvas (Canvas) owns one applier and the one CanvasGestures controller. Each
 * React Flow canvas (the root one, or the inside of an open box) describes itself as a
 * GestureCanvas: how to find a node under a point, select and open it through the same paths the
 * mouse uses, preview and persist a move, and read or set its viewport. Actions always go to the
 * canvas on screen; a gesture begun on another canvas is reverted, never applied.
 *
 * Rules:
 * - a tap selects the node under its pinch-start position (a control inside a node, too, as a
 *   click there does); a second tap on the same node within DOUBLE_PINCH_MS opens it once;
 * - a pinch that starts on a control or a .nodrag area inside a node never drags it;
 * - a drag previews through the canvas's transient positions and writes once, snapped, on drop,
 *   after checking again that the canvas may move that node; cancel only reverts;
 * - a real pointer pressed on the canvas ends any gesture drag or zoom (reverting the drag), and a
 *   gesture that starts while it is held is ignored, so the mouse and a hand never share a node;
 *   a wheel on the canvas interrupts a gesture drag or zoom the same way, but blocks nothing after;
 * - zoom keeps the flow point under the hands' midpoint, clamps to the canvas's own limits, sets
 *   the viewport at most once per animation frame and never moves nodes.
 *
 * Body moves (applyMoves) use the same paths: a pinch's actions pass through (minus a node drag
 * when start_drag has a linked move); the pointer's held point makes the box or connection dot
 * under it the candidate; focus takes the candidate and keeps it until another focus hits
 * something (a miss keeps it): a box is selected as a click does, and with Centre on focus on it
 * is also centred; a move drag carries the focused box from wherever the hand is, or pulls a wire
 * from the focused connection dot: the nearest dot within WIRE_SNAP_PX that can take it lights up,
 * and a committed end over it connects through the store; open and remove act on the focused
 * box; a move zoom is the zoom above; real pointer input ends drag, wire and zoom, as it does a
 * pinch's. Every focus change goes back to the controller in the outcome, including
 * the ones the canvas makes by itself (the box gone, another canvas on screen, an abort).
 */
import { useReactFlow, useStoreApi } from '@xyflow/react'
import { createContext, useContext, useEffect, useMemo, useRef } from 'react'
import type { MoveAction, MoveOutcome } from '../moves/controller'
import type { EdgeRequest } from '../store/workflow'
import type { GestureAction } from './recognizer'

export interface Point {
  x: number
  y: number
}

export interface CanvasViewport {
  x: number
  y: number
  zoom: number
}

/** The canvas area in viewport CSS pixels (gesture positions are relative to its top left). */
export interface GestureBounds {
  left: number
  top: number
  width: number
  height: number
}

/** Two taps on the same node within this many ms open it. */
export const DOUBLE_PINCH_MS = 350
/** The grid the canvas snaps dragged nodes to (the mouse uses the same one). */
export const SNAP_GRID: [number, number] = [8, 8]

export const snapToGrid = (p: Point): Point => ({
  x: SNAP_GRID[0] * Math.round(p.x / SNAP_GRID[0]),
  y: SNAP_GRID[1] * Math.round(p.y / SNAP_GRID[1]),
})

/** What a held point can land on: a box, or one of its connection dots. */
export type GestureTarget =
  | { kind: 'node'; id: string }
  | { kind: 'port'; node: string; port: string; side: 'source' | 'target' }

/** A connection dot is the target within this many px of its centre (it wins over its box). */
export const PORT_HIT_PX = 20
/** A pulled wire's end lights the nearest dot that can take it within this many px. */
export const WIRE_SNAP_PX = 60

/** A connection dot. */
export type GesturePort = Extract<GestureTarget, { kind: 'port' }>

/**
 * The edge a wire between two dots makes: an output to an input as it is, an input pulled to an
 * output the other way round; null for two of the same side.
 */
export function orientWire(from: GesturePort, to: GesturePort): EdgeRequest | null {
  if (from.side === to.side) return null
  const [s, t] = from.side === 'source' ? [from, to] : [to, from]
  return { source: s.node, source_port: s.port, target: t.node, target_port: t.port }
}

/** What the canvas shows for the moves' pointer, in viewport coordinates. */
export interface GestureMarks {
  /** The held target's box. */
  candidate: DOMRect | null
  /** A focused connection's dot (a focused box shows as the selection). */
  focusedPort: DOMRect | null
  /** A wire being pulled, from its dot's centre to the hand; `lit` is the dot it would connect to. */
  wire: { from: Point; to: Point; lit: DOMRect | null } | null
}

/** Where the applier's marks go: only the layer subscribes, so a change re-renders it alone. */
export interface MarksSink {
  set(m: GestureMarks): void
  get(): GestureMarks | null
  subscribe(listener: () => void): () => void
}

export function createMarksSink(): MarksSink {
  let marks: GestureMarks | null = null
  const listeners = new Set<() => void>()
  return {
    set(m) {
      marks = m
      for (const l of listeners) l()
    },
    get: () => marks,
    subscribe(l) {
      listeners.add(l)
      return () => listeners.delete(l)
    },
  }
}

/** One React Flow canvas, as gestures see it. */
export interface GestureCanvas {
  /** The React Flow element: gesture positions are relative to its top left. */
  element(): HTMLElement | null
  /**
   * The eligible node under a viewport point; null over empty canvas, the canvas controls or
   * overlays. `grab` is false on a control or a .nodrag area inside the node: selectable, not draggable.
   */
  nodeAt(clientX: number, clientY: number): NodeHit | null
  /** The connection dot (nearest within PORT_HIT_PX) or else the box under a viewport point. */
  targetAt(clientX: number, clientY: number): GestureTarget | null
  /** The target's on-screen rectangle; null when it is not on this canvas (any more). */
  rectOf(t: GestureTarget): DOMRect | null
  /** Every connection dot on screen, by its viewport centre. */
  ports(): { at: Point; port: GesturePort }[]
  /** True when a wire between the two dots would connect now (see orientWire); changes nothing. */
  canWire(from: GesturePort, to: GesturePort): boolean
  /** Connects the two dots through the store; false when it refused. */
  wire(from: GesturePort, to: GesturePort): boolean
  /** Selects the node as a plain mouse click does. */
  select(id: string): void
  /** Focuses the node: the same path as `select`. */
  focus(id: string): void
  /** Opens the node as the existing double click (or click, for a window) does. */
  open(id: string): void
  /** Removes the node as the canvas's delete does (refused for goal, operator, inside an open box). */
  remove(id: string): void
  /**
   * The node's stored position and type when this canvas may move it now; null when it may not
   * (read-only canvas, node gone, editing locked).
   */
  movable(id: string): { position: Point; kind: string } | null
  /** Shows the node at `p` without saving it; null drops the preview. */
  preview(id: string, p: Point | null): void
  /** Saves the node's new position through the normal persistence path. */
  commit(id: string, p: Point): void
  getViewport(): CanvasViewport
  setViewport(v: CanvasViewport): void
  /** Sets the viewport so the node's centre is the canvas's centre, at the same zoom, no animation. */
  centreOn(id: string): void
  zoomLimits(): { min: number; max: number }
  screenToFlow(p: Point): Point
}

/** A node under a point, and whether a pinch there may drag it. */
export interface NodeHit {
  id: string
  grab: boolean
}

interface Grip {
  hand: string
  /** The canvas the pinch began on; null when none was on screen (the grip is then ignored). */
  target: GestureCanvas | null
  node: string | null
  /** The pinch began where the node may be dragged from (not a control inside it). */
  grab: boolean
  /** Started while a real pointer was held, or taken over by one: nothing it does applies. */
  ignored: boolean
  drag: { base: Point; kind: string; last: Point | null } | null
}

interface Zoom {
  target: GestureCanvas
  baseSep: number
  baseZoom: number
  /** The flow point under the midpoint at zoom start. */
  flow: Point
}

export interface GestureApplierDeps {
  /** Centre on focus was switched by a move (the canvas shows it on its button). */
  onCentre?: (on: boolean) => void
  /** The undo move: the same undo as Ctrl+Z. */
  onUndo?: () => void
  /** The pointer's marks changed (called only on a change). */
  onMarks?: (m: GestureMarks) => void
  now?: () => number
  raf?: (cb: () => void) => number
  cancelRaf?: (id: number) => void
}

export interface GestureApplier {
  /** Applies one batch, in order, to `target` (the canvas on screen; null while none is). */
  apply(
    actions: GestureAction[],
    target: GestureCanvas | null,
    bounds: GestureBounds | null,
    /** Pinch functions that have a linked move: a node drag is dropped when start_drag is one. */
    linked?: readonly string[],
  ): void
  /**
   * Applies the body moves' canvas actions (pause, resume, workflow and stop are not the canvas's);
   * returns what came of them for the controller: a focus that hit nothing, and a move drag that
   * is not carrying (its start was refused, or real input or a canvas change ended it since).
   */
  applyMoves(actions: MoveAction[], target: GestureCanvas | null, bounds: GestureBounds | null): MoveOutcome
  /** Centre on focus on or off (the canvas's button); on, it centres on the focused node at once. */
  setCentre(on: boolean, target: GestureCanvas | null): void
  /** A real pointer went down (true) or up (false) on the canvas. Down ends any gesture drag or zoom. */
  pointer(down: boolean): void
  /** Real input that holds nothing down (a wheel): ends any gesture drag (reverted) or zoom. */
  interrupt(): void
  /** Ends every gesture now, reverting any preview (canvas change, unmount). */
  abort(): void
}

export function createGestureApplier(deps: GestureApplierDeps = {}): GestureApplier {
  const now = deps.now ?? (() => performance.now())
  const raf =
    deps.raf ??
    ((cb: () => void) =>
      typeof requestAnimationFrame === 'function'
        ? requestAnimationFrame(cb)
        : (setTimeout(cb, 16) as unknown as number))
  const cancelRaf =
    deps.cancelRaf ??
    ((id: number) =>
      typeof cancelAnimationFrame === 'function' ? cancelAnimationFrame(id) : clearTimeout(id))

  let grip: Grip | null = null
  let zoom: Zoom | null = null
  let lastTap: { node: string; at: number; target: GestureCanvas } | null = null
  let pointerDown = false
  let pending: { target: GestureCanvas; v: CanvasViewport } | null = null
  let frame: number | null = null
  /** What a move focused, on the canvas it was on screen. */
  let focused: { target: GestureCanvas; what: GestureTarget } | null = null
  /** The focus was dropped where no outcome could say so (abort): the next outcome does. */
  let focusLost = false
  /** The target under the pointer's held point. */
  let candidate: { target: GestureCanvas; what: GestureTarget } | null = null
  let marks: GestureMarks = { candidate: null, focusedPort: null, wire: null }
  let centre = false
  /** A node a move is carrying; `from` is where the hand was at the first follow. */
  let carry: { target: GestureCanvas; node: string; base: Point; kind: string; from: Point | null; last: Point | null } | null = null
  /**
   * A wire a move is pulling from the focused dot: `start` is the dot's centre and `at` the wire's
   * end (both viewport px), `hand` where the hand was at the first follow (frame px).
   */
  let wireCarry: {
    target: GestureCanvas
    from: GesturePort
    start: Point
    hand: Point | null
    at: Point | null
    lit: GesturePort | null
  } | null = null
  /** A carry or wire ended other than by the controller's dragEnd, not yet told (see applyMoves). */
  let carryLost = false
  /** This batch's outcome, as applyMoves returns it. */
  let said: MoveOutcome = {}

  const revert = (g: Grip | null) => {
    if (g?.target && g.drag && g.node && g.drag.last) g.target.preview(g.node, null)
  }

  const flush = () => {
    frame = null
    const p = pending
    pending = null
    if (p) p.target.setViewport(p.v)
  }
  const dropFrame = () => {
    if (frame !== null) cancelRaf(frame)
    frame = null
    pending = null
  }

  const endZoom = () => {
    dropFrame()
    zoom = null
  }

  const endCarry = (lost = true) => {
    if (!carry) return
    if (carry.last) carry.target.preview(carry.node, null)
    carry = null
    if (lost) carryLost = true
  }

  const endWire = (lost = true) => {
    if (!wireCarry) return
    wireCarry = null
    if (lost) carryLost = true
  }

  const focusOn = (target: GestureCanvas, what: GestureTarget) => {
    focused = { target, what }
    if (what.kind !== 'node') return
    target.focus(what.id)
    if (centre) target.centreOn(what.id)
  }
  /** The focused box's id on `target`, or null (nothing, a connection, or another canvas). */
  const focusedNode = (target: GestureCanvas | null): string | null =>
    target && focused?.target === target && focused.what.kind === 'node' ? focused.what.id : null
  /** Drops the focus the canvas holds and tells the controller in this batch's outcome. */
  const dropFocus = () => {
    if (!focused) return
    focused = null
    said.focus = null
  }

  const sameRect = (a: DOMRect | null, b: DOMRect | null) =>
    a === b || (!!a && !!b && a.x === b.x && a.y === b.y && a.width === b.width && a.height === b.height)
  const samePoint = (a: Point, b: Point) => a.x === b.x && a.y === b.y
  const sameWire = (a: GestureMarks['wire'], b: GestureMarks['wire']) =>
    a === b || (!!a && !!b && samePoint(a.from, b.from) && samePoint(a.to, b.to) && sameRect(a.lit, b.lit))
  const sameTarget = (a: GestureTarget, b: GestureTarget) =>
    a.kind === 'node' ? b.kind === 'node' && a.id === b.id : b.kind === 'port' && a.node === b.node && a.port === b.port && a.side === b.side
  const showMarks = () => {
    const w = wireCarry
    // the focused thing shows as focused, never also as the blinking candidate
    const blink = candidate && !(focused?.target === candidate.target && sameTarget(focused.what, candidate.what)) ? candidate : null
    const next: GestureMarks = {
      candidate: blink ? blink.target.rectOf(blink.what) : null,
      focusedPort: focused?.what.kind === 'port' ? focused.target.rectOf(focused.what) : null,
      wire: w ? { from: w.start, to: w.at ?? w.start, lit: w.lit ? w.target.rectOf(w.lit) : null } : null,
    }
    if (sameRect(next.candidate, marks.candidate) && sameRect(next.focusedPort, marks.focusedPort) && sameWire(next.wire, marks.wire)) return
    marks = next
    deps.onMarks?.(next)
  }

  const dragTo = (g: Grip & { target: GestureCanvas }, dx: number, dy: number): Point => {
    const z = g.target.getViewport().zoom || 1
    return snapToGrid({ x: g.drag!.base.x + dx / z, y: g.drag!.base.y + dy / z })
  }

  const zoomTo = (z: Zoom, x: number, y: number, separation: number): CanvasViewport => {
    const { min, max } = z.target.zoomLimits()
    const ratio = z.baseSep > 0 ? separation / z.baseSep : 1
    const k = Math.min(max, Math.max(min, z.baseZoom * ratio))
    return { x: x - z.flow.x * k, y: y - z.flow.y * k, zoom: k }
  }

  const live = (hand: string, target: GestureCanvas | null): (Grip & { target: GestureCanvas }) | null =>
    grip && grip.hand === hand && !grip.ignored && grip.target && grip.target === target
      ? (grip as Grip & { target: GestureCanvas })
      : null

  const one = (
    a: GestureAction,
    target: GestureCanvas | null,
    bounds: GestureBounds | null,
    linked: readonly string[] = [],
  ) => {
    switch (a.type) {
      case 'pinchStart': {
        revert(grip)
        const usable = target && bounds && !pointerDown && !zoom
        const hit = usable ? target.nodeAt(bounds.left + a.x, bounds.top + a.y) : null
        grip = {
          hand: a.hand,
          target,
          node: hit?.id ?? null,
          grab: hit?.grab ?? false,
          ignored: !usable,
          drag: null,
        }
        return
      }
      case 'tap': {
        const g = live(a.hand, target)
        if (!g) return
        if (!g.node) {
          lastTap = null
          return
        }
        const t = now()
        if (lastTap && lastTap.node === g.node && lastTap.target === g.target && t - lastTap.at <= DOUBLE_PINCH_MS) {
          lastTap = null
          g.target.open(g.node)
        } else {
          g.target.select(g.node)
          lastTap = { node: g.node, at: t, target: g.target }
        }
        return
      }
      case 'pinchRelease':
        if (grip?.hand === a.hand) grip = null
        return
      case 'dragStart': {
        const g = live(a.hand, target)
        if (!g || !g.node) return
        lastTap = null
        if (!g.grab) return // a control inside the node: as with the mouse, it does not drag
        if (linked.includes('start_drag')) return // a move picks nodes up, not a pinch
        const m = g.target.movable(g.node)
        if (!m) return
        g.target.select(g.node)
        g.drag = { base: m.position, kind: m.kind, last: null }
        const p = dragTo(g, a.x - a.originX, a.y - a.originY)
        g.drag.last = p
        g.target.preview(g.node, p)
        return
      }
      case 'dragMove': {
        const g = live(a.hand, target)
        if (!g?.drag || !g.node) return
        const p = dragTo(g, a.dx, a.dy)
        g.drag.last = p
        g.target.preview(g.node, p)
        return
      }
      case 'drop': {
        const g = live(a.hand, target)
        if (!g?.drag || !g.node) return
        const p = dragTo(g, a.dx, a.dy)
        const m = g.target.movable(g.node)
        if (m && m.kind === g.drag.kind) g.target.commit(g.node, p)
        g.target.preview(g.node, null)
        g.drag = null
        return
      }
      case 'cancel':
        if (grip?.hand === a.hand) {
          revert(grip)
          grip = null
        }
        return
      case 'zoomStart': {
        endZoom()
        if (!target || !bounds || pointerDown) return
        const v = target.getViewport()
        zoom = {
          target,
          baseSep: a.separation,
          baseZoom: v.zoom,
          flow: target.screenToFlow({ x: bounds.left + a.x, y: bounds.top + a.y }),
        }
        return
      }
      case 'zoomUpdate': {
        if (!zoom || zoom.target !== target) return
        pending = { target: zoom.target, v: zoomTo(zoom, a.x, a.y, a.separation) }
        if (frame === null) frame = raf(flush)
        return
      }
      case 'zoomEnd': {
        if (!zoom) return
        if (zoom.target === target) {
          const v = zoomTo(zoom, a.x, a.y, a.separation)
          dropFrame()
          zoom.target.setViewport(v)
        }
        endZoom()
        return
      }
      default:
        return
    }
  }

  const setCentre = (on: boolean, target: GestureCanvas | null) => {
    centre = on
    const id = focusedNode(target)
    if (on && target && id) target.centreOn(id)
  }

  /** The move-given point (mirrored 0..1 of the canvas) as a viewport point. */
  const client = (b: GestureBounds, p: Point): Point => ({ x: b.left + p.x * b.width, y: b.top + p.y * b.height })

  const oneMove = (a: MoveAction, target: GestureCanvas | null, bounds: GestureBounds | null) => {
    switch (a.type) {
      case 'pinch':
        for (const g of a.actions) one(g, target, bounds, a.linked)
        return
      case 'pointer': {
        const p = target && bounds && a.held ? client(bounds, a.held) : null
        const what = p && target ? target.targetAt(p.x, p.y) : null
        candidate = what && target ? { target, what } : null
        return
      }
      case 'focus': {
        // A miss, real input or no canvas keeps the focus there was: the outcome says nothing.
        if (!target || !bounds || pointerDown) return
        const p = client(bounds, a.at)
        const what = target.targetAt(p.x, p.y)
        if (!what) return
        focusOn(target, what)
        said.focus = what.kind
        return
      }
      case 'select': {
        if (!target || !bounds || pointerDown) return
        const p = client(bounds, a.at)
        const hit = target.nodeAt(p.x, p.y)
        if (hit) target.select(hit.id)
        return
      }
      case 'open': {
        const id = focusedNode(target)
        if (target && id && !pointerDown) target.open(id)
        return
      }
      case 'remove': {
        const id = focusedNode(target)
        if (!target || !id || pointerDown) return
        // The canvas refuses some (goal, operator, inside an open box): the focus goes only with the box.
        const was = target.movable(id)
        target.remove(id)
        if (was && !target.movable(id)) {
          if (candidate?.what.kind === 'node' ? candidate.what.id === id : candidate?.what.node === id) candidate = null
          dropFocus()
        }
        return
      }
      case 'dragStart': {
        endCarry(false)
        endWire(false)
        carryLost = false // this drag is the controller's latest: what ended before is old news
        const free = !pointerDown && !zoom && !grip?.drag
        // A focused connection pulls a wire from its dot.
        if (target && free && focused?.target === target && focused.what.kind === 'port') {
          const r = target.rectOf(focused.what)
          if (!r) {
            said.dragEnded = true
            return
          }
          const start = { x: r.x + r.width / 2, y: r.y + r.height / 2 }
          wireCarry = { target, from: focused.what, start, hand: null, at: null, lit: null }
          return
        }
        const id = focusedNode(target)
        const m = target && id && free ? target.movable(id) : null
        if (!target || !m || !id) {
          said.dragEnded = true
          return
        }
        carry = { target, node: id, base: m.position, kind: m.kind, from: null, last: null }
        return
      }
      case 'dragMove': {
        const w = wireCarry
        if (w && bounds) {
          const hand = { x: a.at.x * bounds.width, y: a.at.y * bounds.height }
          w.hand ??= hand
          const end = { x: w.start.x + hand.x - w.hand.x, y: w.start.y + hand.y - w.hand.y }
          w.at = end
          let best: { port: GesturePort; d: number } | null = null
          for (const p of w.target.ports()) {
            const d = Math.hypot(p.at.x - end.x, p.at.y - end.y)
            if (d <= WIRE_SNAP_PX && (!best || d < best.d) && w.target.canWire(w.from, p.port)) best = { port: p.port, d }
          }
          w.lit = best?.port ?? null
          return
        }
        if (!carry || !bounds) return
        const at = { x: a.at.x * bounds.width, y: a.at.y * bounds.height }
        carry.from ??= at
        const z = carry.target.getViewport().zoom || 1
        const p = snapToGrid({ x: carry.base.x + (at.x - carry.from.x) / z, y: carry.base.y + (at.y - carry.from.y) / z })
        carry.last = p
        carry.target.preview(carry.node, p)
        return
      }
      case 'dragEnd': {
        const w = wireCarry
        if (w) {
          endWire(false)
          if (a.commit && w.lit) w.target.wire(w.from, w.lit)
          return
        }
        const c = carry
        if (!c) return
        if (a.commit && c.last) {
          const m = c.target.movable(c.node)
          if (m && m.kind === c.kind) c.target.commit(c.node, c.last)
        }
        endCarry(false)
        return
      }
      case 'zoomStart': {
        endZoom()
        if (!target || !bounds || pointerDown) return
        zoom = {
          target,
          baseSep: a.separation,
          baseZoom: target.getViewport().zoom,
          flow: target.screenToFlow(client(bounds, a.mid)),
        }
        return
      }
      case 'zoomUpdate': {
        if (!zoom || zoom.target !== target || !bounds) return
        pending = { target: zoom.target, v: zoomTo(zoom, a.mid.x * bounds.width, a.mid.y * bounds.height, a.separation) }
        if (frame === null) frame = raf(flush)
        return
      }
      case 'zoomEnd': {
        if (!zoom) return
        const p = pending
        dropFrame()
        if (p && zoom.target === target) p.target.setViewport(p.v)
        endZoom()
        return
      }
      case 'pan': {
        if (!target || !bounds || pointerDown) return
        const v = target.getViewport()
        target.setViewport({ ...v, x: v.x + a.dx * bounds.width, y: v.y + a.dy * bounds.height })
        return
      }
      case 'undo':
        deps.onUndo?.()
        return
      case 'sessionEnd':
        // the next session's controller starts with nothing focused: so does the canvas
        candidate = null
        dropFocus()
        return
      default:
        return // pause, resume, workflow, centreToggle (the applier's own: see below), stopGestures
    }
  }

  const interrupt = () => {
    endCarry()
    endWire()
    showMarks()
    if (grip) {
      revert(grip)
      grip = { ...grip, ignored: true, drag: null }
    }
    endZoom()
    lastTap = null
  }

  return {
    applyMoves(actions, target, bounds) {
      said = {}
      if (focusLost) said.focus = null
      focusLost = false
      if (carry && carry.target !== target) endCarry()
      if (wireCarry && wireCarry.target !== target) endWire()
      // another canvas, or the box gone (rectOf finds every node: React Flow renders them all, as
      // the canvases do not set onlyRenderVisibleElements)
      if (focused && (focused.target !== target || !focused.target.rectOf(focused.what))) dropFocus()
      if (candidate && candidate.target !== target) candidate = null
      if (zoom && zoom.target !== target) endZoom()
      for (const a of actions) {
        if (a.type === 'centreToggle') {
          setCentre(!centre, target)
          deps.onCentre?.(centre)
        } else oneMove(a, target, bounds)
      }
      if (carryLost) said.dragEnded = true
      carryLost = false
      showMarks()
      return said
    },
    setCentre,
    apply(actions, target, bounds, linked) {
      // A gesture begun on another canvas never lands on this one.
      if (grip && grip.target !== target && !grip.ignored) {
        revert(grip)
        grip = { ...grip, ignored: true, drag: null }
      }
      if (zoom && zoom.target !== target) endZoom()
      if (lastTap && lastTap.target !== target) lastTap = null
      for (const a of actions) one(a, target, bounds, linked)
    },
    pointer(down) {
      pointerDown = down
      if (down) interrupt()
    },
    interrupt,
    abort() {
      revert(grip)
      endCarry()
      endWire()
      if (focused) focusLost = true
      focused = null
      candidate = null
      showMarks()
      grip = null
      endZoom()
      lastTap = null
    },
  }
}

/** Centre on focus as the canvas shows it: a control inside an open box offers the same button. */
export const CentreOnFocus = createContext<{ on: boolean; toggle: () => void } | null>(null)

/** Where an inner canvas (an open box) offers itself to the root canvas's gesture controller. */
export const GestureCanvasSlot = createContext<((canvas: GestureCanvas, present: boolean) => void) | null>(null)

/** Offers `canvas` to the gesture controller while mounted and `ready`; keep it stable across renders. */
export function useOfferGestureCanvas(canvas: GestureCanvas, ready = true): void {
  const offer = useContext(GestureCanvasSlot)
  useEffect(() => {
    if (!offer || !ready) return
    offer(canvas, true)
    return () => offer(canvas, false)
  }, [offer, canvas, ready])
}

/** The canvas's own controls and minimap: never a node. */
const NOT_A_NODE = '.react-flow__panel'
/** Inside a node, where a pinch selects it (as a click does) but never drags it. */
const NO_GRAB = '.nodrag, button, input, textarea, select, a, [contenteditable="true"]'

/**
 * The topmost node under a viewport point inside `root`, as `eligible` allows. The controls, the
 * minimap and overlays above the canvas give null; a control inside a node gives it with grab false.
 */
export function nodeAtPoint(
  root: HTMLElement | null,
  clientX: number,
  clientY: number,
  eligible: (id: string) => boolean,
): NodeHit | null {
  if (!root || typeof document.elementFromPoint !== 'function') return null
  const hit = document.elementFromPoint(clientX, clientY)
  if (!hit || !root.contains(hit) || hit.closest(NOT_A_NODE)) return null
  const node = hit.closest('.react-flow__node')
  const id = node?.getAttribute('data-id')
  if (!node || !id || !eligible(id)) return null
  const control = hit.closest(NO_GRAB)
  return { id, grab: !(control && node.contains(control)) }
}

/** The React Flow element for `t` inside `root`: the node, or its connection dot. */
function targetElement(root: HTMLElement | null, t: GestureTarget): Element | null {
  if (!root) return null
  if (t.kind === 'node') {
    for (const el of root.querySelectorAll('.react-flow__node')) if (el.getAttribute('data-id') === t.id) return el
    return null
  }
  for (const el of root.querySelectorAll('.react-flow__handle'))
    if (el.getAttribute('data-nodeid') === t.node && el.getAttribute('data-handleid') === t.port && el.classList.contains(t.side)) return el
  return null
}

/** The on-screen rectangle of `t` inside `root`; null when it is not there. */
export function rectOfTarget(root: HTMLElement | null, t: GestureTarget): DOMRect | null {
  return targetElement(root, t)?.getBoundingClientRect() ?? null
}

/**
 * What a viewport point inside `root` lands on: the nearest connection dot whose centre is within
 * PORT_HIT_PX (of an `eligible` node), else the node under it. The controls, the minimap and
 * overlays above the canvas give null, as for `nodeAtPoint`.
 */
export function targetAtPoint(
  root: HTMLElement | null,
  clientX: number,
  clientY: number,
  eligible: (id: string) => boolean,
): GestureTarget | null {
  if (!root || typeof document.elementFromPoint !== 'function') return null
  const under = document.elementFromPoint(clientX, clientY)
  if (!under || !root.contains(under) || under.closest(NOT_A_NODE)) return null
  let best: { t: GestureTarget; d: number } | null = null
  for (const el of root.querySelectorAll('.react-flow__handle')) {
    const node = el.getAttribute('data-nodeid')
    const port = el.getAttribute('data-handleid')
    const side = el.classList.contains('source') ? 'source' : el.classList.contains('target') ? 'target' : null
    if (!node || port === null || !side || !eligible(node)) continue
    const r = el.getBoundingClientRect()
    const d = Math.hypot(r.x + r.width / 2 - clientX, r.y + r.height / 2 - clientY)
    if (d <= PORT_HIT_PX && (!best || d < best.d)) best = { t: { kind: 'port', node, port, side }, d }
  }
  if (best) return best.t
  const hit = nodeAtPoint(root, clientX, clientY, eligible)
  return hit ? { kind: 'node', id: hit.id } : null
}

/** Every connection dot of an `eligible` node inside `root` whose centre is on screen there. */
export function portsIn(root: HTMLElement | null, eligible: (id: string) => boolean): { at: Point; port: GesturePort }[] {
  if (!root) return []
  const b = root.getBoundingClientRect()
  const out: { at: Point; port: GesturePort }[] = []
  for (const el of root.querySelectorAll('.react-flow__handle')) {
    const node = el.getAttribute('data-nodeid')
    const port = el.getAttribute('data-handleid')
    const side = el.classList.contains('source') ? 'source' : el.classList.contains('target') ? 'target' : null
    if (!node || port === null || !side || !eligible(node)) continue
    const r = el.getBoundingClientRect()
    const at = { x: r.x + r.width / 2, y: r.y + r.height / 2 }
    if (at.x < b.left || at.x > b.right || at.y < b.top || at.y > b.bottom) continue
    out.push({ at, port: { kind: 'port', node, port, side } })
  }
  return out
}

/** What a canvas supplies about its nodes; the viewport side comes from its React Flow. */
export type GestureNodeHandlers = Pick<
  GestureCanvas,
  | 'element'
  | 'nodeAt'
  | 'targetAt'
  | 'rectOf'
  | 'ports'
  | 'canWire'
  | 'wire'
  | 'select'
  | 'open'
  | 'remove'
  | 'movable'
  | 'preview'
  | 'commit'
>

/**
 * This React Flow canvas as a GestureCanvas, stable while `identity` stays the same (the
 * handlers may change on every render: the latest ones are used). Call it inside the canvas's
 * ReactFlowProvider.
 */
export function useGestureCanvas(identity: string, handlers: GestureNodeHandlers): GestureCanvas {
  const flow = useReactFlow()
  const store = useStoreApi()
  const latest = useRef(handlers)
  useEffect(() => {
    latest.current = handlers
  })
  return useMemo(
    () => {
      void identity // a new canvas (another workflow, say) is a new object
      return {
        element: () => latest.current.element(),
        nodeAt: (x, y) => latest.current.nodeAt(x, y),
        targetAt: (x, y) => latest.current.targetAt(x, y),
        rectOf: (t) => latest.current.rectOf(t),
        ports: () => latest.current.ports(),
        canWire: (from, to) => latest.current.canWire(from, to),
        wire: (from, to) => latest.current.wire(from, to),
        remove: (id) => latest.current.remove(id),
        select: (id) => latest.current.select(id),
        focus: (id) => latest.current.select(id),
        open: (id) => latest.current.open(id),
        movable: (id) => latest.current.movable(id),
        preview: (id, p) => latest.current.preview(id, p),
        commit: (id, p) => latest.current.commit(id, p),
        getViewport: () => flow.getViewport(),
        setViewport: (v) => void flow.setViewport(v, { duration: 0 }),
        centreOn: (id) => {
          const n = store.getState().nodeLookup.get(id)
          const el = latest.current.element()
          if (!n || !el) return
          const r = el.getBoundingClientRect()
          const w = n.measured.width ?? n.width ?? 0
          const h = n.measured.height ?? n.height ?? 0
          const { zoom } = flow.getViewport()
          const at = n.internals.positionAbsolute
          void flow.setViewport(
            { x: r.width / 2 - (at.x + w / 2) * zoom, y: r.height / 2 - (at.y + h / 2) * zoom, zoom },
            { duration: 0 },
          )
        },
        zoomLimits: () => {
          const { minZoom, maxZoom } = store.getState()
          return { min: minZoom, max: maxZoom }
        },
        screenToFlow: (p) => flow.screenToFlowPosition(p, { snapToGrid: false }),
      }
    },
    [identity, flow, store],
  )
}
