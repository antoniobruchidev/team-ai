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
 * - a tap selects the node under its pinch-start position; a second tap on the same node within
 *   DOUBLE_PINCH_MS opens it once;
 * - a drag previews through the canvas's transient positions and writes once, snapped, on drop,
 *   after checking again that the canvas may move that node; cancel only reverts;
 * - a real pointer pressed on the canvas ends any gesture drag or zoom (reverting the drag), and a
 *   gesture that starts while it is held is ignored, so the mouse and a hand never share a node;
 * - zoom keeps the flow point under the hands' midpoint, clamps to the canvas's own limits, sets
 *   the viewport at most once per animation frame and never moves nodes.
 */
import { useReactFlow, useStoreApi } from '@xyflow/react'
import { createContext, useContext, useEffect, useMemo, useRef } from 'react'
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

/** One React Flow canvas, as gestures see it. */
export interface GestureCanvas {
  /** The React Flow element: gesture positions are relative to its top left. */
  element(): HTMLElement | null
  /** The eligible node under a viewport point; null over empty canvas, controls or overlays. */
  nodeAt(clientX: number, clientY: number): string | null
  /** Selects the node as a plain mouse click does. */
  select(id: string): void
  /** Opens the node as the existing double click (or click, for a window) does. */
  open(id: string): void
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
  zoomLimits(): { min: number; max: number }
  screenToFlow(p: Point): Point
}

interface Grip {
  hand: string
  target: GestureCanvas
  node: string | null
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
  now?: () => number
  raf?: (cb: () => void) => number
  cancelRaf?: (id: number) => void
}

export interface GestureApplier {
  /** Applies one batch, in order, to `target` (the canvas on screen; null while none is). */
  apply(actions: GestureAction[], target: GestureCanvas | null, bounds: GestureBounds | null): void
  /** A real pointer went down (true) or up (false) on the canvas. Down ends any gesture drag or zoom. */
  pointer(down: boolean): void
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

  const revert = (g: Grip | null) => {
    if (g?.drag && g.node && g.drag.last) g.target.preview(g.node, null)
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

  const dragTo = (g: Grip, dx: number, dy: number): Point => {
    const z = g.target.getViewport().zoom || 1
    return snapToGrid({ x: g.drag!.base.x + dx / z, y: g.drag!.base.y + dy / z })
  }

  const zoomTo = (z: Zoom, x: number, y: number, separation: number): CanvasViewport => {
    const { min, max } = z.target.zoomLimits()
    const ratio = z.baseSep > 0 ? separation / z.baseSep : 1
    const k = Math.min(max, Math.max(min, z.baseZoom * ratio))
    return { x: x - z.flow.x * k, y: y - z.flow.y * k, zoom: k }
  }

  const live = (hand: string, target: GestureCanvas | null): Grip | null =>
    grip && grip.hand === hand && !grip.ignored && grip.target === target ? grip : null

  const one = (a: GestureAction, target: GestureCanvas | null, bounds: GestureBounds | null) => {
    switch (a.type) {
      case 'pinchStart': {
        revert(grip)
        const usable = target && bounds && !pointerDown && !zoom
        grip = {
          hand: a.hand,
          target: target!,
          node: usable ? target.nodeAt(bounds.left + a.x, bounds.top + a.y) : null,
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

  return {
    apply(actions, target, bounds) {
      // A gesture begun on another canvas never lands on this one.
      if (grip && grip.target !== target && !grip.ignored) {
        revert(grip)
        grip = { ...grip, ignored: true, drag: null }
      }
      if (zoom && zoom.target !== target) endZoom()
      if (lastTap && lastTap.target !== target) lastTap = null
      for (const a of actions) one(a, target, bounds)
    },
    pointer(down) {
      pointerDown = down
      if (!down) return
      if (grip) {
        revert(grip)
        grip = { ...grip, ignored: true, drag: null }
      }
      endZoom()
      lastTap = null
    },
    abort() {
      revert(grip)
      grip = null
      endZoom()
      lastTap = null
    },
  }
}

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

const NOT_A_NODE = '.react-flow__panel, button, input, textarea, select, a, [contenteditable="true"]'

/**
 * The topmost node under a viewport point inside `root`, as `eligible` allows. Controls, the
 * minimap, overlays above the canvas and interactive controls inside a node give null.
 */
export function nodeAtPoint(
  root: HTMLElement | null,
  clientX: number,
  clientY: number,
  eligible: (id: string) => boolean,
): string | null {
  if (!root || typeof document.elementFromPoint !== 'function') return null
  const hit = document.elementFromPoint(clientX, clientY)
  if (!hit || !root.contains(hit) || hit.closest(NOT_A_NODE)) return null
  const id = hit.closest('.react-flow__node')?.getAttribute('data-id')
  return id && eligible(id) ? id : null
}

/** What a canvas supplies about its nodes; the viewport side comes from its React Flow. */
export type GestureNodeHandlers = Pick<
  GestureCanvas,
  'element' | 'nodeAt' | 'select' | 'open' | 'movable' | 'preview' | 'commit'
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
        select: (id) => latest.current.select(id),
        open: (id) => latest.current.open(id),
        movable: (id) => latest.current.movable(id),
        preview: (id, p) => latest.current.preview(id, p),
        commit: (id, p) => latest.current.commit(id, p),
        getViewport: () => flow.getViewport(),
        setViewport: (v) => void flow.setViewport(v, { duration: 0 }),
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
