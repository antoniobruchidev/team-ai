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

export function toFlowNodes(
  workflow: Workflow | null,
  registry: NodeTypeInfo[],
  portsByNode: Record<string, NodePorts>,
  selectedId: string | null,
  measured: Measured = {},
): HarnessFlowNode[] {
  if (!workflow) return []
  return workflow.nodes.map((node) => {
    const info = registry.find((t) => t.name === node.type)
    const ports = portsByNode[node.id] ?? {
      inputs: info?.inputs ?? [],
      outputs: info?.outputs ?? [],
    }
    return {
      id: node.id,
      type: 'harness',
      position: node.position,
      data: { node, info, ports },
      selected: node.id === selectedId,
      deletable: node.type !== 'goal',
      measured: measured[node.id],
    }
  })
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
