// Workflow -> React Flow mapping, kept out of the store so the store stays framework-free.
import type { Edge, Node } from '@xyflow/react'
import type { NodeTypeInfo, WfNode, Workflow } from '../types'
import { isBackEdge, type NodePorts } from './workflow'

export interface HarnessNodeData extends Record<string, unknown> {
  node: WfNode
  info: NodeTypeInfo | undefined
  ports: NodePorts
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

/**
 * Maps workflow nodes to React Flow nodes. Pass the previous result as `prev`:
 * a node whose inputs are referentially unchanged is returned as the same object,
 * so memoized node components skip re-rendering.
 */
export function toFlowNodes(
  workflow: Workflow | null,
  registry: NodeTypeInfo[],
  portsByNode: Record<string, NodePorts>,
  selectedId: string | null,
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
    const selected = node.id === selectedId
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
      deletable: node.type !== 'goal',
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
    selectedId: string | null,
    measured: Measured,
  ): HarnessFlowNode[] =>
    (prev = toFlowNodes(workflow, registry, portsByNode, selectedId, measured, prev))
}

export function toFlowEdges(workflow: Workflow | null, selectedEdges: Set<string> = new Set()): Edge[] {
  if (!workflow) return []
  return workflow.edges.map((e) => ({
    id: e.id,
    source: e.source,
    sourceHandle: e.source_port,
    target: e.target,
    targetHandle: e.target_port,
    className: isBackEdge(e, workflow) ? 'edge-back' : undefined,
    selected: selectedEdges.has(e.id),
  }))
}
