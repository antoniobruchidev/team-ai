import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { NodeTypeInfo, PortInfo, Workflow } from '../types'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: { nodes: vi.fn(), ports: vi.fn(), workflow: vi.fn(), saveWorkflow: vi.fn() },
  }
})

vi.mock('../api/ws', () => ({ connectWorkflow: vi.fn(() => ({ close: vi.fn() })) }))

import { api } from '../api/client'
import { useWorkflow } from '../store/workflow'

const port = (name: string, type: string, required = true, many = false): PortInfo => ({
  name, type, required, many,
})

// 'dyn' derives its input ports from config.inputs; the registry only knows the default ['input'].
const REGISTRY: NodeTypeInfo[] = [
  {
    name: 'goal', family: 'goal', title: 'Goal', description: '',
    inputs: [port('result', 'any', false)], outputs: [port('goal', 'json')],
    config_schema: { properties: {} }, ui: { color: '#fff' },
  },
  {
    name: 'text', family: 'context', title: 'Text', description: '',
    inputs: [], outputs: [port('text', 'text')],
    config_schema: { properties: {} }, ui: { color: '#fff' },
  },
  {
    name: 'dyn', family: 'code', title: 'Dyn', description: '',
    inputs: [port('input', 'any')], outputs: [port('result', 'any')],
    config_schema: { properties: { inputs: { type: 'array', default: ['input'] } } },
    ui: { color: '#fff' },
  },
]

const mocked = vi.mocked(api)

const WF: Workflow = {
  version: 1, name: 'W', slug: 'w',
  nodes: [
    { id: 'goal', type: 'goal', title: '', position: { x: 0, y: 0 }, config: {} },
    { id: 't1', type: 'text', title: '', position: { x: 0, y: 0 }, config: {} },
    { id: 'd1', type: 'dyn', title: '', position: { x: 0, y: 0 }, config: { inputs: ['brief'] } },
  ],
  edges: [
    { id: 'e1', source: 't1', source_port: 'text', target: 'd1', target_port: 'brief', kind: 'data', back: false },
  ],
  settings: { concurrency: 4, max_iterations_per_node: 20 }, revision: 0,
}

beforeEach(() => {
  useWorkflow.setState(useWorkflow.getInitialState(), true)
  mocked.nodes.mockResolvedValue(REGISTRY)
  mocked.workflow.mockResolvedValue({ workflow: structuredClone(WF), issues: [] })
  mocked.saveWorkflow.mockImplementation(async (wf) => ({ workflow: wf, issues: [] }))
})

afterEach(() => vi.clearAllMocks())

describe('open with config-derived ports', () => {
  it('keeps an edge into a config-derived port even when other nodes refresh first', async () => {
    let releaseDyn!: () => void
    const dynGate = new Promise<void>((r) => (releaseDyn = r))
    mocked.ports.mockImplementation(async (type, config) => {
      const t = REGISTRY.find((r) => r.name === type)!
      if (type !== 'dyn') return { inputs: t.inputs, outputs: t.outputs }
      await dynGate // dyn's ports arrive last
      return { inputs: (config.inputs as string[]).map((n) => port(n, 'any')), outputs: t.outputs }
    })
    await useWorkflow.getState().loadRegistry()
    const opening = useWorkflow.getState().open('w')
    await new Promise((r) => setTimeout(r, 0)) // goal and text refreshes land
    releaseDyn()
    await opening
    const s = useWorkflow.getState()
    expect(s.workflow!.edges.map((e) => e.id)).toEqual(['e1'])
    expect(s.issues).toEqual([])
    expect(s.dirty).toBe(false)
  })
})
