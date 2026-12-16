// The TV's canvas: the workflow drawn as the desktop draws it, with every interaction off.
import { Background, BackgroundVariant, ReactFlow, ReactFlowProvider, useReactFlow, type NodeChange } from '@xyflow/react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import HarnessEdge from '../components/edges/HarnessEdge'
import BaseNode from '../components/nodes/BaseNode'
import BoxPort from '../components/nodes/BoxPort'
import { boxFlow, type ViewNode } from '../store/boxFlow'
import { createFlowNodeMapper, toFlowEdges, type Measured } from '../store/flow'
import { useRun } from '../store/run'
import { useWorkflow } from '../store/workflow'
import type { NodeTypeInfo } from '../types'
import { useTvCameraStore } from './camera'
import TvLastRun from './TvLastRun'

const nodeTypes = { harness: BaseNode, boxport: BoxPort }
const edgeTypes = { harness: HarnessEdge }

/** How long a node an edit added or changed glows. */
export const GLOW_MS = 2000
const FIT_PADDING = 0.08
/** A focused node sits in the screen's left part; the last run panel (tv.css, about a third) takes the right. */
const FOCUS_PADDING = { top: '12%', bottom: '12%', left: '8%', right: '44%' } as const
const MOVE_MS = 600
/** React Flow's default floor is 0.5, too close for a big workflow to fit: the TV fits whatever the size. */
const MIN_ZOOM = 0.02

/** The TV's camera. `moved` is a new object whenever the Operator's camera message arrives. With no `focus` it
 * fits the whole level shown, again whenever its set of nodes or its bounding box changes. With a focus it moves
 * to that node once per camera message (as soon as the node has a size), and edits never move it. */
function useTvCamera(nodes: ViewNode[], focus: string | null, moved: object): void {
  const { fitView } = useReactFlow()
  const key = useMemo(() => {
    if (!nodes.length) return ''
    let [x0, y0, x1, y1] = [Infinity, Infinity, -Infinity, -Infinity]
    for (const n of nodes) {
      const w = n.measured?.width ?? 0
      const h = n.measured?.height ?? 0
      x0 = Math.min(x0, n.position.x)
      y0 = Math.min(y0, n.position.y)
      x1 = Math.max(x1, n.position.x + w)
      y1 = Math.max(y1, n.position.y + h)
    }
    const ids = nodes.map((n) => n.id).sort().join(',')
    return `${ids}|${Math.round(x0)},${Math.round(y0)},${Math.round(x1)},${Math.round(y1)}`
  }, [nodes])
  useEffect(() => {
    if (!focus && key) void fitView({ padding: FIT_PADDING, minZoom: MIN_ZOOM, duration: MOVE_MS })
  }, [key, focus, moved, fitView])

  const focusSized = !!focus && !!nodes.find((n) => n.id === focus)?.measured
  const pending = useRef<object | null>(null)
  useEffect(() => {
    pending.current = moved
  }, [moved])
  useEffect(() => {
    if (!focus || !focusSized || pending.current !== moved) return
    pending.current = null
    void fitView({ nodes: [{ id: focus }], padding: FOCUS_PADDING, duration: MOVE_MS, minZoom: MIN_ZOOM })
  }, [focus, focusSized, moved, fitView])
}

/** Ids glowing now: each id in a new `changed` glows for GLOW_MS from when it arrived. */
function useGlow(changed: string[]): ReadonlySet<string> {
  const [glowing, setGlowing] = useState<ReadonlySet<string>>(() => new Set())
  const timers = useRef(new Map<string, ReturnType<typeof setTimeout>>())
  useEffect(() => {
    if (!changed.length) return
    setGlowing((s) => new Set([...s, ...changed]))
    for (const id of changed) {
      clearTimeout(timers.current.get(id))
      timers.current.set(
        id,
        setTimeout(() => {
          timers.current.delete(id)
          setGlowing((s) => {
            const next = new Set(s)
            next.delete(id)
            return next
          })
        }, GLOW_MS),
      )
    }
  }, [changed])
  useEffect(() => {
    const all = timers.current
    return () => all.forEach(clearTimeout)
  }, [])
  return glowing
}

function Flow({ changed }: { changed: string[] }) {
  const workflow = useWorkflow((s) => s.workflow)
  const registry = useWorkflow((s) => s.registry)
  const portsByNode = useWorkflow((s) => s.portsByNode)
  const camera = useTvCameraStore()
  const [mapNodes] = useState(createFlowNodeMapper)
  const [measured, setMeasured] = useState<Measured>({})
  const glowing = useGlow(changed)

  // The level shown: the workflow, or the inside of the innermost open box.
  const box = camera.path.length ? camera.boxes[camera.boxes.length - 1] : undefined
  const types = useMemo(() => new Map<string, NodeTypeInfo>(registry.map((t) => [t.name, t])), [registry])
  const inside = useMemo(
    () => (box ? boxFlow(box, box.node, types, camera.ports, measured) : null),
    [box, types, camera.ports, measured],
  )
  const storeNodes = useMemo(
    (): ViewNode[] => inside?.nodes ?? mapNodes(workflow, registry, portsByNode, null, measured),
    [inside, mapNodes, workflow, registry, portsByNode, measured],
  )
  const nodes = useMemo(
    () => (glowing.size ? storeNodes.map((n) => (glowing.has(n.id) ? { ...n, className: 'tv-glow' } : n)) : storeNodes),
    [storeNodes, glowing],
  )
  useTvCamera(storeNodes, camera.focus, camera)

  // As on the desktop: the wires out of a running node move.
  const runningKey = useRun((s) =>
    Object.keys(s.nodes)
      .filter((id) => s.nodes[id].status === 'running')
      .sort()
      .join(','),
  )
  const edges = useMemo(() => {
    const flow = inside?.edges ?? toFlowEdges(workflow)
    if (!runningKey) return flow
    const running = new Set(runningKey.split(','))
    return flow.map((e) => (running.has(e.source) ? { ...e, className: e.className ? `${e.className} edge-active` : 'edge-active' } : e))
  }, [inside, workflow, runningKey])

  // React Flow draws a node only once its size is known; sizes are the only change the TV takes.
  const onNodesChange = useCallback((changes: NodeChange<ViewNode>[]) => {
    const sizes: Measured = {}
    for (const c of changes) if (c.type === 'dimensions' && c.dimensions) sizes[c.id] = c.dimensions
    if (Object.keys(sizes).length) setMeasured((m) => ({ ...m, ...sizes }))
  }, [])

  const focused = camera.focus ? storeNodes.find((n) => n.id === camera.focus) : undefined
  const focusTitle =
    focused?.type === 'harness' ? focused.data.node.title || focused.data.info?.title || focused.id : (camera.focus ?? '')

  if (!workflow) return null
  return (
    <>
      <ReactFlow
        key={workflow.slug}
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        onNodesChange={onNodesChange}
        nodesDraggable={false}
        nodesConnectable={false}
        nodesFocusable={false}
        edgesFocusable={false}
        elementsSelectable={false}
        panOnDrag={false}
        panOnScroll={false}
        zoomOnScroll={false}
        zoomOnPinch={false}
        zoomOnDoubleClick={false}
        deleteKeyCode={null}
        minZoom={MIN_ZOOM}
        fitView
        fitViewOptions={{ padding: FIT_PADDING, minZoom: MIN_ZOOM }}
        colorMode="dark"
      >
        <Background variant={BackgroundVariant.Lines} gap={24} color="#20232a" bgColor="#191b21" />
      </ReactFlow>
      {camera.focus && (
        <aside className="tv-lastrun">
          <div className="tv-lr-title">{focusTitle}</div>
          <TvLastRun key={camera.focus} nodeId={camera.focus} />
        </aside>
      )}
    </>
  )
}

/** The read-only canvas of the workflow in the stores; nodes in `changed` glow for GLOW_MS. */
export default function TvCanvas({ changed }: { changed: string[] }) {
  return (
    <ReactFlowProvider>
      <Flow changed={changed} />
    </ReactFlowProvider>
  )
}
