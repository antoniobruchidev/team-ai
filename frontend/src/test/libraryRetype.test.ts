import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { NodeTypeInfo, PortInfo, Workflow } from '../types'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { nodes: vi.fn(), ports: vi.fn(), workflow: vi.fn(), saveWorkflow: vi.fn() } }
})
vi.mock('../api/ws', () => ({ connectWorkflow: vi.fn(() => ({ close: vi.fn() })) }))

import { api } from '../api/client'
import { useWorkflow } from '../store/workflow'

const port = (name: string): PortInfo => ({ name, type: 'any', required: true, many: false })
const info = (name: string, inputs: string[], outputs: string[]): NodeTypeInfo => ({
  name, family: 'library', title: name, description: '', inputs: inputs.map(port), outputs: outputs.map(port),
  config_schema: { type: 'object', properties: { key: { type: 'string', default: 'dflt' } } }, ui: {},
  library: { name: 'shout', version: 1, effect: 'read', secrets: [], packages: [] },
})
const REGISTRY: NodeTypeInfo[] = [
  info('lib:shout@1', ['a', 'b'], ['out']),
  info('lib:shout@2', ['a'], ['out']),
]

function workflow(): Workflow {
  const n = (id: string, type: string) => ({ id, type, title: '', position: { x: 1, y: 2 }, config: { key: 'mine' } })
  const e = (id: string, source: string, sp: string, target: string, tp: string) => ({
    id, source, source_port: sp, target, target_port: tp, kind: 'data' as const, back: false,
  })
  return {
    version: 1, name: 'W', slug: 'w', revision: 0,
    nodes: [n('src', 'lib:shout@1'), n('x', 'lib:shout@1'), n('dst', 'lib:shout@1')],
    edges: [e('e1', 'src', 'out', 'x', 'a'), e('e2', 'src', 'out', 'x', 'b'), e('e3', 'x', 'out', 'dst', 'a')],
    settings: { concurrency: 4, max_iterations_per_node: 20 },
  }
}

beforeEach(async () => {
  useWorkflow.setState(useWorkflow.getInitialState(), true)
  vi.mocked(api.nodes).mockResolvedValue(REGISTRY)
  vi.mocked(api.ports).mockImplementation(async (type) => {
    const t = REGISTRY.find((r) => r.name === type)!
    return { inputs: t.inputs, outputs: t.outputs }
  })
  vi.mocked(api.saveWorkflow).mockImplementation(async (wf) => ({ workflow: wf, issues: [] }))
  vi.mocked(api.workflow).mockResolvedValue({ workflow: workflow(), issues: [] })
  await useWorkflow.getState().loadRegistry()
  await useWorkflow.getState().open('w')
})
afterEach(() => vi.clearAllMocks())

describe('retypeNode', () => {
  it('changes the type, keeps id, position and config, and keeps edges whose ports exist', () => {
    useWorkflow.getState().retypeNode('x', 'lib:shout@2')
    const s = useWorkflow.getState()
    const x = s.workflow!.nodes.find((n) => n.id === 'x')!
    expect(x).toMatchObject({ type: 'lib:shout@2', position: { x: 1, y: 2 }, config: { key: 'mine' } })
    expect(s.workflow!.edges.map((e) => e.id)).toEqual(['e1', 'e3'])
    expect(s.dirty).toBe(true)
  })

  it('warns about each edge it drops, with the existing prune message', () => {
    useWorkflow.getState().retypeNode('x', 'lib:shout@2')
    expect(useWorkflow.getState().issues).toContainEqual(
      expect.objectContaining({ level: 'warning', edge_id: 'e2', message: 'removed edge e2: port b no longer exists' }),
    )
  })

  it('takes a replacement config when given one', () => {
    useWorkflow.getState().retypeNode('x', 'lib:shout@2', {})
    expect(useWorkflow.getState().workflow!.nodes.find((n) => n.id === 'x')!.config).toEqual({})
  })
})
