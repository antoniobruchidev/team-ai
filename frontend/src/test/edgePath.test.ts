import { describe, expect, it } from 'vitest'
import { LANE_GAP, LOOP_PAD, isBackward, loopPath } from '../components/edges/path'
import { loopLanes, toFlowEdges } from '../store/flow'
import type { Workflow } from '../types'

describe('edge routing', () => {
  it('isBackward is true when the target sits at or left of the source', () => {
    expect(isBackward(100, 500)).toBe(false)
    expect(isBackward(100, 100 + 2 * LOOP_PAD)).toBe(true)
    expect(isBackward(900, 340)).toBe(true)
  })

  it('loopPath leaves the source rightwards, runs along belowY and enters the target from the left', () => {
    const d = loopPath(900, 200, 340, 220, 400)
    expect(d.startsWith('M900,200')).toBe(true)
    expect(d.endsWith('H340')).toBe(true)
    // the horizontal run under the cards is at belowY, between the two stubs
    expect(d).toContain(`,400`)
    expect(d).toContain(`H${340 - LOOP_PAD + 8}`)
    // no segment of the path is drawn at the cards' height between the two nodes
    const ys = [...d.matchAll(/[ML](-?[\d.]+),(-?[\d.]+)/g)].map((m) => Number(m[2]))
    expect(ys).toEqual([200])
  })

  it('toFlowEdges uses the harness edge type for every edge', () => {
    const wf: Workflow = {
      version: 1, name: 'W', slug: 'w',
      nodes: [
        { id: 'a', type: 'text', title: '', position: { x: 0, y: 0 }, config: {} },
        { id: 'b', type: 'llm_call', title: '', position: { x: 0, y: 0 }, config: {} },
      ],
      edges: [
        { id: 'e1', source: 'a', source_port: 'text', target: 'b', target_port: 'input', kind: 'data', back: false },
        { id: 'e2', source: 'b', source_port: 'text', target: 'b', target_port: 'input', kind: 'data', back: true },
      ],
      settings: { concurrency: 4, max_iterations_per_node: 20 }, revision: 0,
    }
    const edges = toFlowEdges(wf)
    expect(edges.map((e) => e.type)).toEqual(['harness', 'harness'])
    expect(edges.map((e) => e.className)).toEqual([undefined, 'edge-back'])
  })

  it('loopPath offsets each lane further out and down', () => {
    const d0 = loopPath(900, 200, 340, 220, 400, 0)
    const d1 = loopPath(900, 200, 340, 220, 400, 1)
    expect(d0).toContain(`V${400 - 8}`)
    expect(d1).toContain(`V${400 + LANE_GAP - 8}`)
    expect(d1).toContain(`H${900 + LOOP_PAD + LANE_GAP - 8}`)
  })

  it('loopLanes separates overlapping loops and ignores forward edges', () => {
    const node = (id: string, x: number) => ({ id, type: 'text', title: '', position: { x, y: 0 }, config: {} })
    const edge = (id: string, source: string, target: string) => ({
      id, source, source_port: 'o', target, target_port: 'i', kind: 'data' as const, back: false,
    })
    const wf: Workflow = {
      version: 1, name: 'W', slug: 'w',
      nodes: [node('goal', 40), node('draft', 340), node('until', 900), node('far', 1500), node('far2', 1800)],
      edges: [
        edge('fwd', 'draft', 'until'), // forward: no lane
        edge('e6', 'until', 'draft'), // spans 340..900
        edge('e10', 'until', 'goal'), // spans 40..900, overlaps e6
        edge('e11', 'far2', 'far'), // spans 1500..1800, clear of both: reuses lane 0
      ],
      settings: { concurrency: 4, max_iterations_per_node: 20 }, revision: 0,
    }
    const lanes = loopLanes(wf)
    expect(lanes.fwd).toBeUndefined()
    expect(new Set([lanes.e6, lanes.e10])).toEqual(new Set([0, 1]))
    expect(lanes.e11).toBe(0)
    expect(toFlowEdges(wf).map((e) => e.data)).toEqual([{ lane: 0 }, { lane: lanes.e6 }, { lane: lanes.e10 }, { lane: 0 }])
  })
})
