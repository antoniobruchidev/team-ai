import {
  Background,
  BackgroundVariant,
  Controls,
  MiniMap,
  ReactFlow,
  useReactFlow,
  type Connection,
  type Edge,
  type EdgeChange,
  type NodeChange,
} from '@xyflow/react'
import { useCallback, useMemo, useState, type DragEvent, type MouseEvent } from 'react'
import { useRun } from '../store/run'
import { createFlowNodeMapper, toFlowEdges, type HarnessFlowNode, type Measured } from '../store/flow'
import { useWorkflow, type Position } from '../store/workflow'
import { LIBRARY_SEARCH_ID, NODE_DRAG_MIME } from './Library'
import BaseNode from './nodes/BaseNode'

const nodeTypes = { harness: BaseNode }

export default function Canvas() {
  const workflow = useWorkflow((s) => s.workflow)
  const registry = useWorkflow((s) => s.registry)
  const portsByNode = useWorkflow((s) => s.portsByNode)
  const selectedId = useWorkflow((s) => s.selectedId)
  const { screenToFlowPosition } = useReactFlow()

  // View-only state React Flow needs back on every render; not part of the workflow.
  const [measured, setMeasured] = useState<Measured>({})
  const [selectedEdges, setSelectedEdges] = useState<Set<string>>(new Set())
  // Positions of nodes mid-drag; written to the store only when the drag ends.
  const [dragging, setDragging] = useState<Record<string, Position>>({})
  const [mapNodes] = useState(createFlowNodeMapper)

  const storeNodes = useMemo(
    () => mapNodes(workflow, registry, portsByNode, selectedId, measured),
    [mapNodes, workflow, registry, portsByNode, selectedId, measured],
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
        if (c.selected) selected = c.id
        else if (selected === undefined && c.id === store.selectedId) selected = null
      }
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
  }, [])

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
      if (!type) return
      e.preventDefault()
      useWorkflow.getState().addNode(type, screenToFlowPosition({ x: e.clientX, y: e.clientY }))
    },
    [screenToFlowPosition],
  )

  const onDoubleClick = useCallback((e: MouseEvent) => {
    if ((e.target as HTMLElement).classList.contains('react-flow__pane')) {
      document.getElementById(LIBRARY_SEARCH_ID)?.focus()
    }
  }, [])

  return (
    <div className="canvas" onDragOver={onDragOver} onDrop={onDrop} onDoubleClick={onDoubleClick}>
      {workflow && (
        <ReactFlow
          key={workflow.slug}
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          onNodesChange={onNodesChange}
          onEdgesChange={onEdgesChange}
          onEdgesDelete={onEdgesDelete}
          onConnect={onConnect}
          deleteKeyCode={['Delete', 'Backspace']}
          snapToGrid
          snapGrid={[8, 8]}
          zoomOnDoubleClick={false}
          colorMode="dark"
          fitView
          fitViewOptions={{ maxZoom: 1 }}
        >
          <Background variant={BackgroundVariant.Lines} gap={24} color="#20232a" bgColor="#191b21" />
          <MiniMap pannable zoomable nodeColor={(n) => nodeColor(n as HarnessFlowNode)} />
          <Controls />
        </ReactFlow>
      )}
    </div>
  )
}

function nodeColor(n: HarnessFlowNode): string {
  const c = n.data.info?.ui.color
  return typeof c === 'string' ? c : '#8b93a3'
}
