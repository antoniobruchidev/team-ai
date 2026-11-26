import {
  Background,
  BackgroundVariant,
  ControlButton,
  Controls,
  Handle,
  Position,
  ReactFlow,
  ReactFlowProvider,
  type Edge,
  type Node,
  type NodeChange,
  type NodeProps,
} from '@xyflow/react'
import { memo, useCallback, useContext, useEffect, useMemo, useRef, useState, type MouseEvent } from 'react'
import { api } from '../api/client'
import { GROUP_TYPE, isBox, toFlowEdges, type HarnessFlowNode } from '../store/flow'
import { useWindows } from '../store/windows'
import { BOX_SEP, boxKey, useWorkflow, type NodePorts } from '../store/workflow'
import type { InnerGraph, NodeTypeInfo, WfNode, Workflow } from '../types'
import HarnessEdge from './edges/HarnessEdge'
import BaseNode from './nodes/BaseNode'
import CanvasMenu from './CanvasMenu'
import { CentreOnFocus, nodeAtPoint, rectOfTarget, useGestureCanvas, useOfferGestureCanvas } from '../gestures/canvasActions'

/** Whether a click came from a finger: on a touch screen a tap opens a box (no double-click there). */
export function isTap(e: MouseEvent): boolean {
  return (e.nativeEvent as PointerEvent).pointerType === 'touch'
}

interface BoxPortData extends Record<string, unknown> {
  label: string
  side: 'in' | 'out'
}
type BoxPortNode = Node<BoxPortData, 'boxport'>

/** A box input (on the left, wired into the inside) or output (on the right), drawn dashed. */
const BoxPort = memo(function BoxPort({ data }: NodeProps<BoxPortNode>) {
  return (
    <div className={`box-port box-port-${data.side}`}>
      {data.side === 'out' && <Handle type="target" position={Position.Left} id="in" isConnectable={false} />}
      <span>{data.label}</span>
      {data.side === 'in' && <Handle type="source" position={Position.Right} id="out" isConnectable={false} />}
    </div>
  )
})

const nodeTypes = { harness: BaseNode, boxport: BoxPort }
const edgeTypes = { harness: HarnessEdge }
type ViewNode = HarnessFlowNode | BoxPortNode

const PORT_GAP_X = 260 // box inputs sit this far left of the leftmost inner node
const OUT_GAP_X = 340 // box outputs this far right of the rightmost inner node's left edge
const PORT_GAP_Y = 80

/** Ports a nested group shows before the backend computes them: its graph's own inputs and outputs. */
function groupPorts(node: WfNode): NodePorts {
  const g = node.config as unknown as Partial<InnerGraph>
  return {
    inputs: (g.inputs ?? []).map((p) => ({ name: p.name, type: p.type, required: true, many: false })),
    outputs: (g.outputs ?? []).map((p) => ({ name: p.name, type: p.type, required: true, many: false })),
  }
}

/** Each inner node's ports, keyed by its path id, as the backend derives them from its config. */
function useInnerPorts(nodes: WfNode[], prefix: string): Record<string, NodePorts> {
  const [ports, setPorts] = useState<Record<string, NodePorts>>({})
  useEffect(() => {
    let live = true
    for (const n of nodes) {
      api.ports(n.type, n.config).then(
        (p) => live && setPorts((all) => ({ ...all, [prefix + n.id]: p })),
        () => {}, // keep the registry's ports
      )
    }
    return () => {
      live = false
    }
  }, [nodes, prefix])
  return ports
}

function Inside() {
  const path = useWorkflow((s) => s.openPath)
  const key = boxKey(path)
  const box = useWorkflow((s) => s.openBoxes[key])
  const registry = useWorkflow((s) => s.registry)
  const selectedId = useWorkflow((s) => s.selectedId)
  const graph = box?.graph
  const prefix = key + BOX_SEP
  const innerNodes = useMemo(() => graph?.nodes ?? [], [graph])
  const fetched = useInnerPorts(innerNodes, prefix)
  const [menu, setMenu] = useState<{ x: number; y: number } | null>(null)
  const closeMenu = useCallback(() => setMenu(null), [])

  const types = useMemo(() => new Map<string, NodeTypeInfo>(registry.map((t) => [t.name, t])), [registry])

  const nodes = useMemo((): ViewNode[] => {
    if (!graph) return []
    const inner: HarnessFlowNode[] = graph.nodes.map((n) => {
      const id = prefix + n.id
      const info = types.get(n.type)
      const ports =
        fetched[id] ??
        (n.type === GROUP_TYPE ? groupPorts(n) : { inputs: info?.inputs ?? [], outputs: info?.outputs ?? [] })
      return {
        id,
        type: 'harness',
        position: n.position,
        // The path id is what run events and node history call it.
        data: { node: { ...n, id }, info, ports, readOnly: true },
        selected: selectedId === id,
        draggable: false,
        connectable: false,
        deletable: false,
      }
    })
    const xs = graph.nodes.map((n) => n.position.x)
    const ys = graph.nodes.map((n) => n.position.y)
    const left = xs.length ? Math.min(...xs) : 0
    const right = xs.length ? Math.max(...xs) : 0
    const top = ys.length ? Math.min(...ys) : 0
    const optional = new Set(box.optional)
    const port = (name: string, side: 'in' | 'out', i: number): BoxPortNode => ({
      id: `${side}:${name}`,
      type: 'boxport',
      position: { x: side === 'in' ? left - PORT_GAP_X : right + OUT_GAP_X, y: top + i * PORT_GAP_Y },
      data: { side, label: side === 'in' ? `▸ ${name}${optional.has(name) ? '?' : ''}` : `${name} ▸` },
      selectable: false,
      draggable: false,
      connectable: false,
      deletable: false,
    })
    return [
      ...inner,
      ...graph.inputs.map((p, i) => port(p.name, 'in', i)),
      ...graph.outputs.map((p, i) => port(p.name, 'out', i)),
    ]
  }, [graph, box, types, fetched, prefix, selectedId])

  const edges = useMemo((): Edge[] => {
    if (!graph) return []
    const asWorkflow = {
      nodes: graph.nodes.map((n) => ({ ...n, id: prefix + n.id })),
      edges: graph.edges.map((e) => ({ ...e, id: prefix + e.id, source: prefix + e.source, target: prefix + e.target })),
    } as unknown as Workflow
    const wire = (id: string, source: string, sourceHandle: string, target: string, targetHandle: string): Edge => ({
      id, type: 'harness', data: { lane: 0 }, source, sourceHandle, target, targetHandle, className: 'edge-box-port',
    })
    return [
      ...toFlowEdges(asWorkflow),
      ...graph.inputs.flatMap((p) =>
        p.targets.map(([node, port]) => wire(`in:${p.name}->${node}:${port}`, `in:${p.name}`, 'out', prefix + node, port)),
      ),
      ...graph.outputs.map((p) => wire(`${p.node}:${p.port}->out:${p.name}`, prefix + p.node, p.port, `out:${p.name}`, 'in')),
    ].map((e) => ({ ...e, selectable: false, deletable: false, focusable: false, reconnectable: false }))
  }, [graph, prefix])

  // Only selection reaches the store: nothing inside moves, connects or goes away.
  const onNodesChange = useCallback((changes: NodeChange<ViewNode>[]) => {
    for (const c of changes) {
      if (c.type !== 'select') continue
      if (c.selected) useWorkflow.getState().select(c.id)
      else if (useWorkflow.getState().selectedId === c.id) useWorkflow.getState().select(null)
    }
  }, [])

  const openInner = useCallback(
    (node: ViewNode) => {
      if (node.type !== 'harness' || !isBox(node.data.node, node.data.info)) return false
      void useWorkflow.getState().openBox(node.id.slice(prefix.length))
      return true
    },
    [prefix],
  )
  const onNodeDoubleClick = useCallback((_e: MouseEvent, node: ViewNode) => openInner(node), [openInner])
  const onNodeClick = useCallback((e: MouseEvent, node: ViewNode) => {
    if (isTap(e) && openInner(node)) return
    // A Display or Picker inside opens its window, as on the canvas: its run id is the path id.
    if (node.type === 'harness' && ['display', 'picker'].includes(node.data.node.type)) useWindows.getState().openDisplay(node.id)
  }, [openInner])
  const onContextMenu = useCallback((e: MouseEvent | globalThis.MouseEvent) => {
    e.preventDefault()
    setMenu({ x: e.clientX, y: e.clientY })
  }, [])

  // Gestures here navigate as the mouse does: select, open, zoom. Nothing inside moves.
  const flowRef = useRef<HTMLDivElement>(null)
  const nodesRef = useRef(nodes)
  useEffect(() => {
    nodesRef.current = nodes
  })
  const flowEl = () => flowRef.current
  const gestureCanvas = useGestureCanvas(key, {
    element: flowEl,
    nodeAt: (x, y) => nodeAtPoint(flowEl(), x, y, (id) => nodesRef.current.some((n) => n.id === id && n.type === 'harness')),
    // Boxes only here: nothing inside is wired or removed by a gesture.
    targetAt: (x, y) => {
      const hit = nodeAtPoint(flowEl(), x, y, (id) => nodesRef.current.some((n) => n.id === id && n.type === 'harness'))
      return hit ? { kind: 'node', id: hit.id } : null
    },
    rectOf: (t) => rectOfTarget(flowEl(), t),
    ports: () => [],
    canWire: () => false,
    wire: () => false,
    remove: () => {},
    select: (id) => {
      const was = useWorkflow.getState().selectedId
      onNodesChange([
        ...(was && was !== id ? [{ type: 'select' as const, id: was, selected: false }] : []),
        { type: 'select', id, selected: true },
      ])
    },
    open: (id) => {
      const node = nodesRef.current.find((n) => n.id === id)
      if (!node || openInner(node)) return
      if (node.type === 'harness' && ['display', 'picker'].includes(node.data.node.type)) useWindows.getState().openDisplay(id)
    },
    movable: () => null,
    preview: () => {},
    commit: () => {},
  })
  useOfferGestureCanvas(gestureCanvas, !!box)
  const centre = useContext(CentreOnFocus)

  if (!box) return <div className="box-view-loading insp-muted">opening…</div>
  return (
    <>
      <ReactFlow
        ref={flowRef}
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        onNodesChange={onNodesChange}
        onNodeClick={onNodeClick}
        onNodeDoubleClick={onNodeDoubleClick}
        onPaneContextMenu={onContextMenu}
        onNodeContextMenu={onContextMenu}
        nodesDraggable={false}
        nodesConnectable={false}
        edgesFocusable={false}
        edgesReconnectable={false}
        deleteKeyCode={null}
        zoomOnDoubleClick={false}
        colorMode="dark"
        fitView
        fitViewOptions={{ maxZoom: 1 }}
      >
        <Background variant={BackgroundVariant.Lines} gap={24} color="#20232a" bgColor="#191b21" />
        <Controls showInteractive={false}>
          {centre && (
            <ControlButton
              title="Centre on focus"
              aria-label="Centre on focus"
              aria-pressed={centre.on}
              className={centre.on ? 'centre-on' : undefined}
              onClick={centre.toggle}
            >
              <span aria-hidden="true">&#9678;</span>
            </ControlButton>
          )}
        </Controls>
      </ReactFlow>
      {menu && <CanvasMenu x={menu.x} y={menu.y} nodeId={null} readOnly onClose={closeMenu} />}
    </>
  )
}

/** The inside of the open box, read-only, on the whole canvas. Each level has its own view, so it
 * fits its own nodes and never touches the outer canvas's viewport. */
export default function BoxView() {
  const key = useWorkflow((s) => boxKey(s.openPath))
  return (
    <div className="box-view">
      <ReactFlowProvider key={key}>
        <Inside />
      </ReactFlowProvider>
    </div>
  )
}
