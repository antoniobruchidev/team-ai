import { describe, expect, it } from 'vitest'
import { toFlowNodes } from '../store/flow'
import type { NodeTypeInfo, Workflow } from '../types'

const REGISTRY: NodeTypeInfo[] = [
  {
    name: 'text', family: 'context', title: 'Text', description: '',
    inputs: [], outputs: [{ name: 'text', type: 'text', required: true, many: false }],
    config_schema: {}, ui: { color: '#7c9cff' },
  },
]

const WF: Workflow = {
  version: 1, name: 'W', slug: 'w',
  nodes: [
    { id: 'a', type: 'text', title: '', position: { x: 0, y: 0 }, config: { text: 'a' } },
    { id: 'b', type: 'text', title: '', position: { x: 10, y: 0 }, config: { text: 'b' } },
  ],
  edges: [],
  settings: { concurrency: 4, max_iterations_per_node: 20 }, revision: 0,
}

describe('flow mapping', () => {
  it('toFlowNodes reuses unchanged node objects', () => {
    const first = toFlowNodes(WF, REGISTRY, {}, null)
    const same = toFlowNodes(WF, REGISTRY, {}, null, {}, first)
    expect(same[0]).toBe(first[0])
    expect(same[1]).toBe(first[1])

    const edited: Workflow = {
      ...WF,
      nodes: [WF.nodes[0], { ...WF.nodes[1], config: { text: 'changed' } }],
    }
    const next = toFlowNodes(edited, REGISTRY, {}, null, {}, same)
    expect(next[0]).toBe(first[0])
    expect(next[1]).not.toBe(first[1])
    expect(next[1].data.node.config).toEqual({ text: 'changed' })

    const selected = toFlowNodes(edited, REGISTRY, {}, 'a', {}, next)
    expect(selected[0]).not.toBe(next[0])
    expect(selected[0].selected).toBe(true)
    expect(selected[1]).toBe(next[1])
  })
})
