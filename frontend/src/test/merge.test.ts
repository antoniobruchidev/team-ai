import { describe, expect, it } from 'vitest'
import { mergeWorkflows } from '../store/merge'
import type { WfEdge, WfNode, Workflow } from '../types'

const node = (id: string, config: Record<string, unknown> = {}): WfNode => ({
  id, type: 'text', title: '', position: { x: 0, y: 0 }, config,
})

const edge = (source: string, target: string): WfEdge => ({
  id: `${source}:text->${target}:text`, source, source_port: 'text', target, target_port: 'text',
  kind: 'data', back: false,
})

const wf = (revision: number, nodes: WfNode[], edges: WfEdge[] = []): Workflow => ({
  version: 1, name: 'W', slug: 'w', nodes, edges,
  settings: { concurrency: 4, max_iterations_per_node: 20 }, revision,
})

const ids = (w: Workflow) => w.nodes.map((n) => n.id).sort()

describe('mergeWorkflows', () => {
  it('keeps a local config edit and a remote added node', () => {
    const base = wf(1, [node('a', { text: 'old' })])
    const local = wf(1, [node('a', { text: 'mine' })])
    const remote = wf(2, [node('a', { text: 'old' }), node('b')])
    const out = mergeWorkflows(base, local, remote)
    expect(ids(out)).toEqual(['a', 'b'])
    expect(out.nodes.find((n) => n.id === 'a')!.config).toEqual({ text: 'mine' })
  })

  it('drops a node removed locally even when remote changed it', () => {
    const base = wf(1, [node('a', { text: 'old' }), node('g')])
    const local = wf(1, [node('g')])
    const remote = wf(2, [node('a', { text: 'theirs' }), node('g')])
    expect(ids(mergeWorkflows(base, local, remote))).toEqual(['g'])
  })

  it('lets local win when both sides changed the same node', () => {
    const base = wf(1, [node('a', { text: 'old' })])
    const local = wf(1, [node('a', { text: 'mine' })])
    const remote = wf(2, [node('a', { text: 'theirs' })])
    expect(mergeWorkflows(base, local, remote).nodes[0].config).toEqual({ text: 'mine' })
  })

  it('takes the remote version of a node local did not touch, and remote removals', () => {
    const base = wf(1, [node('a', { text: 'old' }), node('b')])
    const local = wf(1, [node('a', { text: 'old' }), node('b')])
    const remote = wf(2, [node('a', { text: 'theirs' })])
    const out = mergeWorkflows(base, local, remote)
    expect(ids(out)).toEqual(['a'])
    expect(out.nodes[0].config).toEqual({ text: 'theirs' })
  })

  it('treats config key order as unchanged', () => {
    const base = wf(1, [node('a', { x: 1, y: 2 })])
    const local = wf(1, [node('a', { y: 2, x: 1 })])
    const remote = wf(2, [node('a', { x: 9, y: 2 })])
    expect(mergeWorkflows(base, local, remote).nodes[0].config).toEqual({ x: 9, y: 2 })
  })

  it('drops a new local edge whose target the remote removed', () => {
    const base = wf(1, [node('a'), node('b')])
    const local = wf(1, [node('a'), node('b')], [edge('a', 'b')])
    const remote = wf(2, [node('a')])
    const out = mergeWorkflows(base, local, remote)
    expect(ids(out)).toEqual(['a'])
    expect(out.edges).toEqual([])
  })

  it('merges edges by id: local additions, local removals, remote additions', () => {
    const nodes = [node('a'), node('b'), node('c')]
    const base = wf(1, nodes, [edge('a', 'b')])
    const local = wf(1, nodes, [edge('b', 'c')]) // removed a->b, added b->c
    const remote = wf(2, nodes, [edge('a', 'b'), edge('a', 'c')]) // added a->c
    const out = mergeWorkflows(base, local, remote)
    expect(out.edges.map((e) => e.id).sort()).toEqual([edge('a', 'c').id, edge('b', 'c').id].sort())
  })

  it('keeps a local back toggle over the remote edge', () => {
    const nodes = [node('a'), node('b')]
    const base = wf(1, nodes, [edge('a', 'b')])
    const local = wf(1, nodes, [{ ...edge('a', 'b'), back: true }])
    const remote = wf(2, nodes, [edge('a', 'b')])
    expect(mergeWorkflows(base, local, remote).edges[0].back).toBe(true)
  })

  it("takes the remote's revision and name", () => {
    const base = wf(1, [node('a')])
    const local = { ...wf(1, [node('a')]), name: 'mine' }
    const remote = { ...wf(5, [node('a')]), name: 'theirs' }
    const out = mergeWorkflows(base, local, remote)
    expect(out.revision).toBe(5)
    expect(out.name).toBe('theirs')
  })
})
