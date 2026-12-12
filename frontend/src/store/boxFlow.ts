// The inside of a box as React Flow nodes and edges: its inner nodes (path ids), its port nodes and their wires.
import type { Edge, Node } from '@xyflow/react'
import type { BoxData } from '../api/client'
import type { InnerGraph, NodeTypeInfo, WfNode, Workflow } from '../types'
import { GROUP_TYPE, toFlowEdges, type HarnessFlowNode, type Measured } from './flow'
import { BOX_SEP, type NodePorts } from './workflow'

export interface BoxPortData extends Record<string, unknown> {
  label: string
  side: 'in' | 'out'
}
export type BoxPortNode = Node<BoxPortData, 'boxport'>
export type ViewNode = HarnessFlowNode | BoxPortNode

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

/** Box `box` (open at joined key `key`) drawn read-only: each inner node's id is `key + '.' + its id`, its ports
 * from `ports` (by path id) or else the registry's; `measured` sizes, by id, are passed on to React Flow. */
export function boxFlow(
  box: BoxData,
  key: string,
  types: Map<string, NodeTypeInfo>,
  ports: Record<string, NodePorts>,
  measured: Measured,
): { nodes: ViewNode[]; edges: Edge[] } {
  const graph = box.graph
  const prefix = key + BOX_SEP
  const inner: HarnessFlowNode[] = graph.nodes.map((n) => {
    const id = prefix + n.id
    const info = types.get(n.type)
    const nodePorts =
      ports[id] ?? (n.type === GROUP_TYPE ? groupPorts(n) : { inputs: info?.inputs ?? [], outputs: info?.outputs ?? [] })
    return {
      id,
      type: 'harness',
      position: n.position,
      // The path id is what run events and node history call it.
      data: { node: { ...n, id }, info, ports: nodePorts, readOnly: true },
      draggable: false,
      connectable: false,
      deletable: false,
      ...(measured[id] ? { measured: measured[id] } : {}),
    }
  })
  const xs = graph.nodes.map((n) => n.position.x)
  const ys = graph.nodes.map((n) => n.position.y)
  const left = xs.length ? Math.min(...xs) : 0
  const right = xs.length ? Math.max(...xs) : 0
  const top = ys.length ? Math.min(...ys) : 0
  const optional = new Set(box.optional)
  const port = (name: string, side: 'in' | 'out', i: number): BoxPortNode => {
    const id = `${side}:${name}`
    return {
      id,
      type: 'boxport',
      position: { x: side === 'in' ? left - PORT_GAP_X : right + OUT_GAP_X, y: top + i * PORT_GAP_Y },
      data: { side, label: side === 'in' ? `▸ ${name}${optional.has(name) ? '?' : ''}` : `${name} ▸` },
      selectable: false,
      draggable: false,
      connectable: false,
      deletable: false,
      ...(measured[id] ? { measured: measured[id] } : {}),
    }
  }
  const nodes: ViewNode[] = [
    ...inner,
    ...graph.inputs.map((p, i) => port(p.name, 'in', i)),
    ...graph.outputs.map((p, i) => port(p.name, 'out', i)),
  ]

  const asWorkflow = {
    nodes: graph.nodes.map((n) => ({ ...n, id: prefix + n.id })),
    edges: graph.edges.map((e) => ({ ...e, id: prefix + e.id, source: prefix + e.source, target: prefix + e.target })),
  } as unknown as Workflow
  const wire = (id: string, source: string, sourceHandle: string, target: string, targetHandle: string): Edge => ({
    id, type: 'harness', data: { lane: 0 }, source, sourceHandle, target, targetHandle, className: 'edge-box-port',
  })
  const edges = [
    ...toFlowEdges(asWorkflow),
    ...graph.inputs.flatMap((p) =>
      p.targets.map(([node, port]) => wire(`in:${p.name}->${node}:${port}`, `in:${p.name}`, 'out', prefix + node, port)),
    ),
    ...graph.outputs.map((p) => wire(`${p.node}:${p.port}->out:${p.name}`, prefix + p.node, p.port, `out:${p.name}`, 'in')),
  ].map((e) => ({ ...e, selectable: false, deletable: false, focusable: false, reconnectable: false }))
  return { nodes, edges }
}
