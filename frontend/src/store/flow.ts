// Workflow -> React Flow mapping, kept out of the store so the store stays framework-free.
import type { Edge, Node } from '@xyflow/react'
import type { NodeTypeInfo, WfNode, Workflow } from '../types'
import { isBackEdge, type NodePorts } from './workflow'

export interface HarnessNodeData extends Record<string, unknown> {
  node: WfNode
  info: NodeTypeInfo | undefined
  ports: NodePorts
  /** A node shown inside an open box: it can be looked at, not changed. */
  readOnly?: boolean
}

/** The built-in type of an unpublished box. */
export const GROUP_TYPE = 'group'

/** Whether a node is a box: an unpublished group or a published master node. */
export const isBox = (node: WfNode, info: NodeTypeInfo | undefined): boolean =>
  node.type === GROUP_TYPE || !!info?.library?.master

/** How many nodes a box holds: a group's own graph, or the count its master version reports. */
export function insideCount(node: WfNode, info: NodeTypeInfo | undefined): number {
  if (node.type === GROUP_TYPE) return Array.isArray(node.config.nodes) ? node.config.nodes.length : 0
  return info?.library?.inside ?? 0
}

export type HarnessFlowNode = Node<HarnessNodeData, 'harness'>

export type Measured = Record<string, { width: number; height: number }>

const registryMaps = new WeakMap<NodeTypeInfo[], Map<string, NodeTypeInfo>>()

function registryMap(registry: NodeTypeInfo[]): Map<string, NodeTypeInfo> {
  let map = registryMaps.get(registry)
  if (!map) {
    map = new Map(registry.map((t) => [t.name, t]))
    registryMaps.set(registry, map)
  }
  return map
}

/** The selection: one node id (or none), or every selected node's id. */
export type Selection = string | null | ReadonlySet<string>

const isSelected = (selection: Selection, id: string) =>
  selection === null || typeof selection === 'string' ? id === selection : selection.has(id)

/**
 * Maps workflow nodes to React Flow nodes. Pass the previous result as `prev`:
 * a node whose inputs are referentially unchanged is returned as the same object,
 * so memoized node components skip re-rendering.
 */
export function toFlowNodes(
  workflow: Workflow | null,
  registry: NodeTypeInfo[],
  portsByNode: Record<string, NodePorts>,
  selection: Selection,
  measured: Measured = {},
  prev: HarnessFlowNode[] = [],
): HarnessFlowNode[] {
  if (!workflow) return []
  const types = registryMap(registry)
  const prevById = new Map(prev.map((n) => [n.id, n]))
  return workflow.nodes.map((node) => {
    const info = types.get(node.type)
    const known = portsByNode[node.id]
    const inputs = known?.inputs ?? info?.inputs ?? []
    const outputs = known?.outputs ?? info?.outputs ?? []
    const selected = isSelected(selection, node.id)
    const old = prevById.get(node.id)
    if (
      old &&
      old.data.node === node &&
      old.data.info === info &&
      old.data.ports.inputs === inputs &&
      old.data.ports.outputs === outputs &&
      old.selected === selected &&
      old.measured === measured[node.id]
    ) {
      return old
    }
    return {
      id: node.id,
      type: 'harness',
      position: node.position,
      data: { node, info, ports: known ?? { inputs, outputs } },
      selected,
      deletable: node.type !== 'goal' && node.type !== 'operator',
      measured: measured[node.id],
    }
  })
}

/** Stateful wrapper around toFlowNodes that remembers its previous output. */
export function createFlowNodeMapper() {
  let prev: HarnessFlowNode[] = []
  return (
    workflow: Workflow | null,
    registry: NodeTypeInfo[],
    portsByNode: Record<string, NodePorts>,
    selection: Selection,
    measured: Measured,
  ): HarnessFlowNode[] =>
    (prev = toFlowNodes(workflow, registry, portsByNode, selection, measured, prev))
}

/**
 * Lane per edge that will be drawn as a loop (its target node is not right of its source node).
 * Loops whose horizontal spans overlap would share the corridor under the cards, and only the
 * topmost would be clickable, so they are assigned distinct lanes with a greedy interval colouring.
 */
export function loopLanes(workflow: Workflow): Record<string, number> {
  const x = new Map(workflow.nodes.map((n) => [n.id, n.position.x]))
  const spans = workflow.edges
    .filter((e) => e.kind !== 'tool' && x.has(e.source) && x.has(e.target) && x.get(e.target)! <= x.get(e.source)!)
    .map((e) => ({ id: e.id, from: x.get(e.target)!, to: x.get(e.source)! }))
    .sort((a, b) => a.from - b.from || a.to - b.to || a.id.localeCompare(b.id))
  const laneEnd: number[] = [] // rightmost x occupied per lane
  const lanes: Record<string, number> = {}
  for (const s of spans) {
    let lane = laneEnd.findIndex((end) => end < s.from)
    if (lane === -1) lane = laneEnd.length
    laneEnd[lane] = s.to
    lanes[s.id] = lane
  }
  return lanes
}

export function toFlowEdges(workflow: Workflow | null, selectedEdges: Set<string> = new Set()): Edge[] {
  if (!workflow) return []
  const lanes = loopLanes(workflow)
  return workflow.edges.map((e) => ({
    id: e.id,
    type: 'harness',
    data: { lane: lanes[e.id] ?? 0 },
    source: e.source,
    sourceHandle: e.source_port,
    target: e.target,
    targetHandle: e.target_port,
    className: e.kind === 'tool' ? 'edge-tool' : isBackEdge(e, workflow) ? 'edge-back' : undefined,
    selected: selectedEdges.has(e.id),
  }))
}
