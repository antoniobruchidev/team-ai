import {
  Background,
  BackgroundVariant,
  ControlButton,
  Controls,
  MiniMap,
  ReactFlow,
  useReactFlow,
  type Connection,
  type Edge,
  type EdgeChange,
  type NodeChange,
  type Viewport,
} from '@xyflow/react'
import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent, type MouseEvent } from 'react'
import { useRun } from '../store/run'
import { useWindows } from '../store/windows'
import { createFlowNodeMapper, isBox, toFlowEdges, type HarnessFlowNode, type Measured } from '../store/flow'
import { boxKey, isValidToolConnection, useWorkflow, type Position } from '../store/workflow'
import {
  createGestureApplier,
  createMarksSink,
  CentreOnFocus,
  GestureCanvasSlot,
  nodeAtPoint,
  orientWire,
  portsIn,
  rectOfTarget,
  targetAtPoint,
  SNAP_GRID,
  useGestureCanvas,
  type GestureBounds,
  type GestureCanvas,
  type GesturePort,
} from '../gestures/canvasActions'
import type { GestureAction } from '../gestures/recognizer'
import type { MoveAction } from '../moves/controller'
import CanvasGestures from './CanvasGestures'
import GestureMarksLayer from './GestureMarks'
import { LIBRARY_SEARCH_ID, NODE_DRAG_MIME } from './Library'
import HarnessEdge from './edges/HarnessEdge'
import BaseNode from './nodes/BaseNode'
import BoxView, { isTap } from './BoxView'
import CanvasMenu from './CanvasMenu'
import { useDismiss } from './menuHooks'
import { isEditable } from './isEditable'

const nodeTypes = { harness: BaseNode }
const edgeTypes = { harness: HarnessEdge }


/** Right-click menu for one edge. */
function EdgeMenu({ x, y, edgeId, onClose }: { x: number; y: number; edgeId: string; onClose: () => void }) {
  const ref = useRef<HTMLDivElement>(null)
  useDismiss(ref, onClose)
  return (
    <div className="edge-menu" role="menu" ref={ref} style={{ left: x, top: y }}>
      <button
        type="button"
        role="menuitem"
        onClick={() => {
          useWorkflow.getState().toggleBack(edgeId)
          onClose()
        }}
      >
        Toggle back-edge <kbd>B</kbd>
      </button>
    </div>
  )
}

/** The selected nodes still on the canvas, as the menu offers them to Group. */
function selectedNodesOf(picked: ReadonlySet<string>): string[] {
  const nodes = useWorkflow.getState().workflow?.nodes ?? []
  return nodes.filter((n) => picked.has(n.id)).map((n) => n.id)
}

export default function Canvas() {
  const workflow = useWorkflow((s) => s.workflow)
  const registry = useWorkflow((s) => s.registry)
  const portsByNode = useWorkflow((s) => s.portsByNode)
  const selectedId = useWorkflow((s) => s.selectedId)
  const boxOpen = useWorkflow((s) => s.openPath.length > 0)
  const canUndo = useWorkflow((s) => s.canUndo)
  const openKey = useWorkflow((s) => boxKey(s.openPath))
  const { screenToFlowPosition, getViewport } = useReactFlow()
  // The canvas's viewport when a box was opened from it: the canvas comes back to it on close.
  const [outerView, setOuterView] = useState<{ slug: string; viewport: Viewport } | null>(null)

  // View-only state React Flow needs back on every render; not part of the workflow.
  const [measured, setMeasured] = useState<Measured>({})
  const [selectedEdges, setSelectedEdges] = useState<Set<string>>(new Set())
  // Positions of nodes mid-drag; written to the store only when the drag ends.
  const [dragging, setDragging] = useState<Record<string, Position>>({})
  const [mapNodes] = useState(createFlowNodeMapper)
  const [edgeMenu, setEdgeMenu] = useState<{ x: number; y: number; edgeId: string } | null>(null)
  const closeEdgeMenu = useCallback(() => setEdgeMenu(null), [])
  const [canvasMenu, setCanvasMenu] = useState<{ x: number; y: number; nodeId: string | null; selection: string[] } | null>(null)
  // Every selected node (shift-click, or a drag box); the store's selectedId is the one inspected.
  const [picked, setPicked] = useState<ReadonlySet<string>>(() => new Set())
  const pickedRef = useRef(picked)
  const setPickedNow = useCallback((next: ReadonlySet<string>) => {
    pickedRef.current = next
    setPicked(next)
  }, [])
  // A selection made elsewhere (the store picks a copy, drops a removed node, opens a workflow).
  useEffect(() => {
    const was = pickedRef.current
    if (selectedId === null ? was.size === 0 : was.has(selectedId)) return
    setPickedNow(new Set(selectedId === null ? [] : [selectedId]))
  }, [selectedId, setPickedNow])
  const selection = useMemo(() => (picked.size ? picked : selectedId), [picked, selectedId])
  const selectedNodes = useCallback(() => selectedNodesOf(pickedRef.current), [])
  const closeCanvasMenu = useCallback(() => setCanvasMenu(null), [])

  // Ctrl+Z (Cmd+Z) undoes the last canvas edit; a text field keeps its own undo.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.key !== 'z' && e.key !== 'Z') || !(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey) return
      if (isEditable(e.target)) return
      e.preventDefault()
      useWorkflow.getState().undo()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  // B toggles the back-edge flag of every selected edge.
  useEffect(() => {
    if (!selectedEdges.size) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'b' && e.key !== 'B') return
      if (e.ctrlKey || e.metaKey || e.altKey || isEditable(e.target)) return
      e.preventDefault()
      for (const id of selectedEdges) useWorkflow.getState().toggleBack(id)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [selectedEdges])

  const storeNodes = useMemo(
    () => mapNodes(workflow, registry, portsByNode, selection, measured),
    [mapNodes, workflow, registry, portsByNode, selection, measured],
  )
  const nodes = useMemo(
    () =>
      storeNodes.map((n) =>
        dragging[n.id] ? { ...n, position: dragging[n.id], dragging: true } : n,
      ),
    [storeNodes, dragging],
  )
  // Comma-joined ids keep the selector's result a primitive, so unrelated run events don't re-render.
  const runningKey = useRun((s) =>
    Object.keys(s.nodes)
      .filter((id) => s.nodes[id].status === 'running')
      .sort()
      .join(','),
  )
  const flowEdges = useMemo(() => toFlowEdges(workflow, selectedEdges), [workflow, selectedEdges])
  const edges = useMemo(() => {
    if (!runningKey) return flowEdges
    const running = new Set(runningKey.split(','))
    return flowEdges.map((e) =>
      running.has(e.source)
        ? { ...e, className: e.className ? `${e.className} edge-active` : 'edge-active' }
        : e,
    )
  }, [flowEdges, runningKey])

  const onNodesChange = useCallback((changes: NodeChange<HarnessFlowNode>[]) => {
    const store = useWorkflow.getState()
    const sizes: Measured = {}
    const moving: Record<string, Position> = {}
    const dropped: string[] = []
    let selected: string | null | undefined
    let nextPicked: Set<string> | null = null
    for (const c of changes) {
      if (c.type === 'position') {
        if (c.dragging && c.position) moving[c.id] = c.position
        else {
          if (c.position) store.moveNode(c.id, c.position)
          dropped.push(c.id)
        }
      } else if (c.type === 'dimensions' && c.dimensions) sizes[c.id] = c.dimensions
      else if (c.type === 'remove') store.removeNode(c.id)
      else if (c.type === 'select') {
        nextPicked ??= new Set(pickedRef.current)
        if (c.selected) {
          selected = c.id
          nextPicked.add(c.id)
        } else {
          nextPicked.delete(c.id)
          if (selected === undefined && c.id === store.selectedId) selected = null
        }
      }
    }
    if (nextPicked) {
      // Inspect another selected node rather than none when the inspected one is deselected.
      if (selected === null && nextPicked.size) selected = [...nextPicked].pop()!
      setPickedNow(nextPicked)
    }
    if (selected !== undefined) store.select(selected)
    if (Object.keys(sizes).length) setMeasured((m) => ({ ...m, ...sizes }))
    if (Object.keys(moving).length || dropped.length) {
      setDragging((d) => {
        const next = { ...d, ...moving }
        for (const id of dropped) delete next[id]
        return next
      })
    }
  }, [setPickedNow])

  const onEdgesChange = useCallback((changes: EdgeChange[]) => {
    const picks = changes.filter((c) => c.type === 'select')
    if (!picks.length) return
    setSelectedEdges((prev) => {
      const next = new Set(prev)
      for (const c of picks) {
        if (c.selected) next.add(c.id)
        else next.delete(c.id)
      }
      return next
    })
  }, [])

  const onEdgesDelete = useCallback((deleted: Edge[]) => {
    for (const e of deleted) useWorkflow.getState().removeEdge(e.id)
  }, [])

  const onEdgeContextMenu = useCallback((e: MouseEvent, edge: Edge) => {
    e.preventDefault()
    setEdgeMenu({ x: e.clientX, y: e.clientY, edgeId: edge.id })
  }, [])

  // Right-click, or a long-press on a phone (which the browser reports as a context menu).
  const onPaneContextMenu = useCallback((e: MouseEvent | globalThis.MouseEvent) => {
    e.preventDefault()
    setCanvasMenu({ x: e.clientX, y: e.clientY, nodeId: null, selection: selectedNodes() })
  }, [selectedNodes])

  // Double-click a box (a tap on a touch screen) to see its inside.
  const openBoxNode = useCallback(
    (node: HarnessFlowNode) => {
      const slug = useWorkflow.getState().workflow?.slug
      if (!slug || !isBox(node.data.node, node.data.info)) return false
      setOuterView({ slug, viewport: getViewport() })
      void useWorkflow.getState().openBox(node.id)
      return true
    },
    [getViewport],
  )

  const onNodeClick = useCallback((e: MouseEvent, node: HarnessFlowNode) => {
    if (isTap(e) && openBoxNode(node)) return
    if (node.data.node.type === 'display' || node.data.node.type === 'picker') useWindows.getState().openDisplay(node.id)
  }, [openBoxNode])

  const onNodeDoubleClick = useCallback((_e: MouseEvent, node: HarnessFlowNode) => {
    openBoxNode(node)
  }, [openBoxNode])

  const onNodeContextMenu = useCallback((e: MouseEvent, node: { id: string }) => {
    e.preventDefault()
    setCanvasMenu({ x: e.clientX, y: e.clientY, nodeId: node.id, selection: selectedNodes() })
  }, [selectedNodes])

  // A tool handle only joins a tools handle (and the store vets the rest on drop).
  const isValidConnection = useCallback((c: Edge | Connection) => isValidToolConnection(c), [])

  const onConnect = useCallback((c: Connection) => {
    if (!c.sourceHandle || !c.targetHandle) return
    useWorkflow.getState().connect({
      source: c.source,
      source_port: c.sourceHandle,
      target: c.target,
      target_port: c.targetHandle,
    })
  }, [])

  const onDragOver = useCallback((e: DragEvent) => {
    if (!e.dataTransfer.types.includes(NODE_DRAG_MIME)) return
    e.preventDefault()
    e.dataTransfer.dropEffect = 'move'
  }, [])

  const onDrop = useCallback(
    (e: DragEvent) => {
      const type = e.dataTransfer.getData(NODE_DRAG_MIME)
      if (!type || useWorkflow.getState().openPath.length) return
      e.preventDefault()
      useWorkflow.getState().addNode(type, screenToFlowPosition({ x: e.clientX, y: e.clientY }))
    },
    [screenToFlowPosition],
  )

  const onDoubleClick = useCallback((e: MouseEvent) => {
    if (useWorkflow.getState().openPath.length) return
    if ((e.target as HTMLElement).classList.contains('react-flow__pane')) {
      document.getElementById(LIBRARY_SEARCH_ID)?.focus()
    }
  }, [])

  // ---- Hand gestures: one controller, applied to the canvas on screen (this one or an open box).
  const flowRef = useRef<HTMLDivElement>(null)
  const nodesRef = useRef(nodes)
  useEffect(() => {
    nodesRef.current = nodes
  })
  const slug = workflow?.slug ?? ''
  /** The edge a gesture wire would ask for, while this canvas is the one being edited. */
  const wireRequest = (from: GesturePort, to: GesturePort) => {
    const s = useWorkflow.getState()
    return s.openPath.length || s.workflow?.slug !== slug ? null : orientWire(from, to)
  }
  const rootCanvas = useGestureCanvas(slug, {
    element: () => flowRef.current,
    nodeAt: (x, y) => nodeAtPoint(flowRef.current, x, y, (id) => nodesRef.current.some((n) => n.id === id)),
    targetAt: (x, y) => targetAtPoint(flowRef.current, x, y, (id) => nodesRef.current.some((n) => n.id === id)),
    rectOf: (t) => rectOfTarget(flowRef.current, t),
    ports: () => portsIn(flowRef.current, (id) => nodesRef.current.some((n) => n.id === id)),
    canWire: (from, to) => {
      const req = wireRequest(from, to)
      return !!req && useWorkflow.getState().canConnect(req)
    },
    wire: (from, to) => {
      const req = wireRequest(from, to)
      return !!req && useWorkflow.getState().connect(req)
    },
    remove: (id) => useWorkflow.getState().removeNode(id),
    // As a plain click: this node selected, every other one not.
    select: (id) =>
      onNodesChange([
        ...[...pickedRef.current].filter((p) => p !== id).map((p) => ({ type: 'select' as const, id: p, selected: false })),
        { type: 'select', id, selected: true },
      ]),
    // As a double click opens a box, and a click a Display or Picker window.
    open: (id) => {
      const node = nodesRef.current.find((n) => n.id === id)
      if (!node || openBoxNode(node)) return
      if (node.data.node.type === 'display' || node.data.node.type === 'picker') useWindows.getState().openDisplay(id)
    },
    movable: (id) => {
      const s = useWorkflow.getState()
      if (s.openPath.length || s.workflow?.slug !== slug) return null
      const n = s.workflow.nodes.find((x) => x.id === id)
      return n ? { position: n.position, kind: n.type } : null
    },
    preview: (id, p) =>
      setDragging((d) => {
        if (p) return { ...d, [id]: p }
        if (!(id in d)) return d
        const next = { ...d }
        delete next[id]
        return next
      }),
    commit: (id, p) => useWorkflow.getState().moveNode(id, p),
  })
  const [boxCanvas, setBoxCanvas] = useState<GestureCanvas | null>(null)
  const offerBoxCanvas = useCallback(
    (c: GestureCanvas, present: boolean) => setBoxCanvas((cur) => (present ? c : cur === c ? null : cur)),
    [],
  )
  const active = !workflow ? null : boxOpen ? boxCanvas : rootCanvas
  // Centre on focus: per tab, not saved; a move or the button flips it.
  const [centred, setCentred] = useState(false)
  // The marks go straight to their layer: a mark that changes every frame re-renders only it.
  const [marksSink] = useState(createMarksSink)
  const [applier] = useState(() => createGestureApplier({ onCentre: setCentred, onMarks: marksSink.set, onUndo: () => useWorkflow.getState().undo() }))
  // The on-screen canvas's area, as last measured; another canvas has none until it is measured.
  const [area, setArea] = useState<{ canvas: GestureCanvas; bounds: GestureBounds } | null>(null)
  const bounds = active && area?.canvas === active ? area.bounds : null
  const live = useRef({ active, bounds })
  useEffect(() => {
    live.current = { active, bounds }
  })
  // Another canvas on screen: whatever a hand was doing on the old one is reverted.
  useEffect(() => () => applier.abort(), [applier, active])
  useEffect(() => {
    const el = active?.element()
    if (!active || !el) return
    const measure = () => {
      const r = el.getBoundingClientRect()
      setArea((m) => {
        const b = m?.canvas === active ? m.bounds : null
        return b && b.left === r.left && b.top === r.top && b.width === r.width && b.height === r.height
          ? m
          : { canvas: active, bounds: { left: r.left, top: r.top, width: r.width, height: r.height } }
      })
    }
    measure()
    const ro = typeof ResizeObserver === 'function' ? new ResizeObserver(measure) : null
    ro?.observe(el)
    window.addEventListener('resize', measure)
    window.addEventListener('scroll', measure, true)
    return () => {
      ro?.disconnect()
      window.removeEventListener('resize', measure)
      window.removeEventListener('scroll', measure, true)
    }
  }, [active])
  // A real pointer on the canvas wins over a hand: it ends a gesture drag or zoom and blocks new ones.
  // Its release is heard in the capture phase (nothing can stop it on the way), and a context menu
  // or a window losing focus also ends it: either can swallow the pointerup.
  useEffect(() => {
    const up = () => applier.pointer(false)
    const ends = ['pointerup', 'pointercancel', 'contextmenu'] as const
    for (const ev of ends) window.addEventListener(ev, up, true)
    window.addEventListener('blur', up) // a button released outside the window never reports it
    return () => {
      for (const ev of ends) window.removeEventListener(ev, up, true)
      window.removeEventListener('blur', up)
    }
  }, [applier])
  const onPointerDownCapture = useCallback(() => applier.pointer(true), [applier])
  // A wheel zoom or scroll ends a gesture drag or zoom, but holds nothing down.
  const onWheelCapture = useCallback(() => applier.interrupt(), [applier])
  // The keyboard wins too: a key on the canvas ends a gesture drag or zoom.
  const onKeyDownCapture = onWheelCapture
  const onGestures = useCallback(
    (actions: GestureAction[]) => applier.apply(actions, live.current.active, live.current.bounds),
    [applier],
  )

  const onMoves = useCallback(
    (actions: MoveAction[]) => applier.applyMoves(actions, live.current.active, live.current.bounds),
    [applier],
  )
  // The one path for the button: the applier centres once and the state follows (a move's toggle
  // reaches setCentred through the applier's onCentre).
  const centreOffer = useMemo(
    () => ({
      on: centred,
      toggle: () => {
        applier.setCentre(!centred, live.current.active)
        setCentred(!centred)
      },
    }),
    [applier, centred],
  )
  const toggleCentre = centreOffer.toggle

  const restored = outerView && outerView.slug === workflow?.slug ? outerView.viewport : undefined

  return (
    <div
      className="canvas"
      onDragOver={onDragOver}
      onDrop={onDrop}
      onDoubleClick={onDoubleClick}
      onPointerDownCapture={onPointerDownCapture}
      onWheelCapture={onWheelCapture}
      onKeyDownCapture={onKeyDownCapture}
    >
      {workflow && boxOpen && (
        <GestureCanvasSlot.Provider value={offerBoxCanvas}>
          <CentreOnFocus.Provider value={centreOffer}>
            <BoxView />
          </CentreOnFocus.Provider>
        </GestureCanvasSlot.Provider>
      )}
      {workflow && !boxOpen && (
        <ReactFlow
          ref={flowRef}
          key={workflow.slug}
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          edgeTypes={edgeTypes}
          onNodesChange={onNodesChange}
          onEdgesChange={onEdgesChange}
          onEdgesDelete={onEdgesDelete}
          onEdgeContextMenu={onEdgeContextMenu}
          onPaneContextMenu={onPaneContextMenu}
          onNodeContextMenu={onNodeContextMenu}
          onNodeClick={onNodeClick}
          onNodeDoubleClick={onNodeDoubleClick}
          onConnect={onConnect}
          isValidConnection={isValidConnection}
          deleteKeyCode={['Delete', 'Backspace']}
          snapToGrid
          snapGrid={SNAP_GRID}
          zoomOnDoubleClick={false}
          colorMode="dark"
          {...(restored ? { defaultViewport: restored } : { fitView: true })}
          fitViewOptions={{ maxZoom: 1 }}
        >
          <Background variant={BackgroundVariant.Lines} gap={24} color="#20232a" bgColor="#191b21" />
          <MiniMap pannable zoomable nodeColor={(n) => nodeColor(n as HarnessFlowNode)} />
          <Controls>
            <ControlButton
              title="Centre on focus"
              aria-label="Centre on focus"
              aria-pressed={centred}
              className={centred ? 'centre-on' : undefined}
              onClick={toggleCentre}
            >
              <span aria-hidden="true">&#9678;</span>
            </ControlButton>
            <ControlButton title="Undo (Ctrl+Z)" aria-label="Undo" disabled={!canUndo || boxOpen} onClick={() => useWorkflow.getState().undo()}>
              <span aria-hidden="true">&#8630;</span>
            </ControlButton>
          </Controls>
        </ReactFlow>
      )}
      {edgeMenu && <EdgeMenu {...edgeMenu} onClose={closeEdgeMenu} />}
      {canvasMenu && <CanvasMenu {...canvasMenu} onClose={closeCanvasMenu} />}
      {bounds && <GestureMarksLayer sink={marksSink} bounds={bounds} />}
      {workflow && <CanvasGestures slug={workflow.slug} bounds={bounds} canvasKey={openKey} onActions={onGestures} onMoves={onMoves} />}
    </div>
  )
}

function nodeColor(n: HarnessFlowNode): string {
  const c = n.data.info?.ui.color
  return typeof c === 'string' ? c : '#8b93a3'
}
