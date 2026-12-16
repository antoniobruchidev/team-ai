import {
  Background,
  BackgroundVariant,
  Controls,
  ReactFlow,
  ReactFlowProvider,
  type NodeChange,
} from '@xyflow/react'
import { useCallback, useEffect, useMemo, useRef, useState, type MouseEvent } from 'react'
import { api } from '../api/client'
import { boxFlow, type ViewNode } from '../store/boxFlow'
import { isBox, type Measured } from '../store/flow'
import { useWindows } from '../store/windows'
import { BOX_SEP, boxKey, useWorkflow, type NodePorts } from '../store/workflow'
import type { NodeTypeInfo, WfNode } from '../types'
import HarnessEdge from './edges/HarnessEdge'
import BaseNode from './nodes/BaseNode'
import BoxPort from './nodes/BoxPort'
import CanvasMenu from './CanvasMenu'
import { nodeAtPoint, useGestureCanvas, useOfferGestureCanvas } from '../gestures/canvasActions'

/** Whether a click came from a finger: on a touch screen a tap opens a box (no double-click there). */
export function isTap(e: MouseEvent): boolean {
  return (e.nativeEvent as PointerEvent).pointerType === 'touch'
}

const nodeTypes = { harness: BaseNode, boxport: BoxPort }
const edgeTypes = { harness: HarnessEdge }
const NO_SIZES: Measured = {}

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

  const flow = useMemo(() => (box ? boxFlow(box, key, types, fetched, NO_SIZES) : null), [box, key, types, fetched])
  const nodes = useMemo(
    (): ViewNode[] => (flow ? flow.nodes.map((n) => (n.type === 'harness' ? { ...n, selected: selectedId === n.id } : n)) : []),
    [flow, selectedId],
  )
  const edges = useMemo(() => flow?.edges ?? [], [flow])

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
        <Controls showInteractive={false} />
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
