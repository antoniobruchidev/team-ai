import { act, cleanup, render, waitFor } from '@testing-library/react'
import { afterEach, beforeAll, beforeEach, expect, test, vi } from 'vitest'
import { setTvData, type BoxData } from '../api/client'
import { initialRunData, useRun } from '../store/run'
import { useWorkflow } from '../store/workflow'
import type { NodeTypeInfo, WfNode, Workflow } from '../types'
import { applyTvMessage } from './applyFeed'
import { useTvCameraStore } from './camera'
import TvCanvas, { GLOW_MS } from './TvCanvas'

beforeAll(() => {
  class RO {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  globalThis.ResizeObserver ??= RO as unknown as typeof ResizeObserver
  globalThis.DOMMatrixReadOnly ??= class {
    m22 = 1
    constructor() {}
  } as unknown as typeof DOMMatrixReadOnly
})

const TEXT: NodeTypeInfo = {
  name: 'text', family: 'x', title: 'Text', description: '', inputs: [], outputs: [{ name: 'text', type: 'text', required: true, many: false }],
  config_schema: {}, ui: {},
}
const node = (id: string, x: number): WfNode => ({ id, type: 'text', title: `Title ${id}`, position: { x, y: 0 }, config: {} })
const wf = (ids: string[]): Workflow =>
  ({ version: 1, name: 'a', slug: 'a', revision: 1, nodes: ids.map((id, i) => node(id, i * 300)), edges: [], settings: {} }) as unknown as Workflow

beforeEach(() => {
  useWorkflow.setState({ ...useWorkflow.getInitialState() })
  useRun.setState({ ...initialRunData() })
  applyTvMessage({ type: 'snapshot', v: 1, workflow: wf(['n1', 'n2']), registry: [TEXT], ports: {}, run: null, events: [] }, new Map())
  useTvCameraStore.getState().reset()
  setTvData({ nodeLastRun: async () => null, blob: async () => ({ value: null }) })
})
afterEach(() => {
  cleanup()
  setTvData(null)
  vi.useRealTimers()
})

const flowNode = (id: string) => document.querySelector(`.react-flow__node[data-id="${id}"]`) as HTMLElement | null

test('draws the nodes of a snapshot, with no minimap and no controls', () => {
  const { container } = render(<TvCanvas changed={[]} />)
  expect(flowNode('n1')).not.toBeNull()
  expect(flowNode('n2')).not.toBeNull()
  expect(container.textContent).toContain('Title n1')
  expect(container.querySelector('.react-flow__minimap')).toBeNull()
  expect(container.querySelector('.react-flow__controls')).toBeNull()
})

test('a changed node glows for GLOW_MS, then stops', () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  const view = render(<TvCanvas changed={[]} />)
  expect(flowNode('n2')?.classList.contains('tv-glow')).toBe(false)
  view.rerender(<TvCanvas changed={['n2']} />)
  expect(flowNode('n2')?.classList.contains('tv-glow')).toBe(true)
  expect(flowNode('n1')?.classList.contains('tv-glow')).toBe(false)
  act(() => vi.advanceTimersByTime(GLOW_MS - 1))
  expect(flowNode('n2')?.classList.contains('tv-glow')).toBe(true)
  act(() => vi.advanceTimersByTime(1))
  expect(flowNode('n2')?.classList.contains('tv-glow')).toBe(false)
})

const BOX: BoxData = {
  node: 'b1', type: 'group', title: 'Box', published: false, registry_name: null, optional: [],
  graph: {
    nodes: [node('render', 0)],
    edges: [],
    inputs: [{ name: 'prompt', type: 'text', targets: [['render', 'text']] }],
    outputs: [{ name: 'image', type: 'text', node: 'render', port: 'text' }],
  },
}
const camera = (path: string[], focus: string | null, boxes: BoxData[] = []) =>
  act(() => {
    applyTvMessage({ type: 'camera', v: 1, path, focus, boxes, ports: {} }, new Map())
  })

test("draws the open box's inner nodes with their path ids", () => {
  render(<TvCanvas changed={[]} />)
  camera(['b1'], null, [BOX])
  expect(flowNode('b1.render')).not.toBeNull()
  expect(flowNode('n1')).toBeNull()
  expect(flowNode('n2')).toBeNull()
  expect(document.body.textContent).toContain('prompt')
  camera([], null)
  expect(flowNode('n1')).not.toBeNull()
  expect(flowNode('b1.render')).toBeNull()
})

test('shows the last run panel only while a node is focused', async () => {
  render(<TvCanvas changed={[]} />)
  expect(document.querySelector('.tv-lastrun')).toBeNull()
  camera([], 'n1')
  expect(document.querySelector('.tv-lastrun')).not.toBeNull()
  expect(document.querySelector('.tv-lastrun')?.textContent).toContain('Title n1')
  await waitFor(() => expect(document.querySelector('.tv-lastrun')?.textContent).toContain('No runs yet'))
  camera([], null)
  expect(document.querySelector('.tv-lastrun')).toBeNull()
})
