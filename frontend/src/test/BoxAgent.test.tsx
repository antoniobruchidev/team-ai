import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: {
      secrets: vi.fn(), library: vi.fn(), nodeLastRun: vi.fn(), nodeHistory: vi.fn(),
      box: vi.fn(), agentProfiles: vi.fn(), operator: vi.fn(),
      nodes: vi.fn(), ports: vi.fn(), workflow: vi.fn(), saveWorkflow: vi.fn(),
    },
  }
})
vi.mock('../api/ws', () => ({ connectWorkflow: vi.fn(() => ({ close: vi.fn() })) }))

import { ApiError, api } from '../api/client'
import Inspector from '../components/Inspector'
import { useOperator } from '../store/operator'
import { useWorkflow } from '../store/workflow'
import type { NodeTypeInfo, OperatorStatus, WfNode, Workflow } from '../types'

const GROUP: NodeTypeInfo = {
  name: 'group', family: 'box', title: 'Group', description: '', inputs: [], outputs: [],
  config_schema: { type: 'object', properties: { nodes: { type: 'array' }, edges: { type: 'array' } } },
  ui: {}, library: null,
}

const MASTER: NodeTypeInfo = {
  name: 'lib:orders@2', family: 'library', title: 'Orders', description: '', inputs: [], outputs: [],
  config_schema: { type: 'object', properties: {} }, ui: {},
  library: {
    name: 'orders', version: 2, registry_name: 'orders[docker][v2]', master: true, inside: 3, secrets: [], packages: [],
  } as never,
}

const inner = { nodes: [], edges: [], inputs: [], outputs: [] }
const group = (agent?: WfNode['agent']): WfNode => ({
  id: 'g1', type: 'group', title: 'Checks', position: { x: 0, y: 0 }, config: inner, ...(agent ? { agent } : {}),
})

const status = (agent: OperatorStatus['agent']) => ({ agent } as OperatorStatus)

const select = (node: WfNode, info: NodeTypeInfo) =>
  useWorkflow.setState({
    registry: [info],
    selectedId: node.id,
    openPath: [],
    portsByNode: {},
    workflow: { slug: 'w', nodes: [node], edges: [] } as never,
  } as never)

const current = () => useWorkflow.getState().workflow!.nodes[0]

beforeEach(() => {
  for (const f of Object.values(api)) vi.mocked(f).mockReset()
  vi.mocked(api.secrets).mockResolvedValue({ secrets: [] } as never)
  vi.mocked(api.library).mockResolvedValue([])
  vi.mocked(api.agentProfiles).mockResolvedValue([
    { name: 'watch', actions: [] },
    { name: 'ops', actions: ['restart_service'] },
  ])
  vi.mocked(api.box).mockResolvedValue({
    node: 'g1', type: 'group', title: 'Checks', published: false, registry_name: null, agent: null, optional: [], graph: inner,
  } as never)
  vi.mocked(api.operator).mockResolvedValue(status('claude_code'))
  useOperator.setState({ status: status('claude_code') })
})
afterEach(cleanup)

describe("A box's Agent section", () => {
  it('sets, edits and removes the agent of the box in the workflow', async () => {
    select(group(), GROUP)
    render(<Inspector />)
    const section = within(screen.getByRole('group', { name: 'Agent' }))
    const profile = section.getByLabelText('Profile')
    expect(profile).toHaveValue('')
    expect(within(profile).getByRole('option', { name: 'No agent' })).toBeInTheDocument()
    await section.findByRole('option', { name: 'watch' })
    await userEvent.selectOptions(profile, 'watch')
    expect(current().agent).toEqual({ profile: 'watch', instructions: '' })
    expect(useWorkflow.getState().dirty).toBe(true)
    await userEvent.type(section.getByLabelText('Instructions'), 'Rerun flaky steps.')
    expect(current().agent).toEqual({ profile: 'watch', instructions: 'Rerun flaky steps.' })
    await userEvent.selectOptions(profile, 'No agent')
    expect('agent' in current()).toBe(false)
    expect(screen.queryByText('Box agents need a Claude Code Operator.')).toBeNull()
  })

  it('shows the tagged registry name the backend reads for the box', async () => {
    vi.mocked(api.box).mockResolvedValue({
      node: 'm', type: 'lib:orders@2', title: 'Orders', published: true,
      registry_name: 'orders[docker][v2][watch]', agent: { profile: 'watch', instructions: '' }, optional: [], graph: inner,
    } as never)
    select({ id: 'm', type: 'lib:orders@2', title: '', position: { x: 0, y: 0 }, config: {}, agent: { profile: 'watch', instructions: '' } }, MASTER)
    render(<Inspector />)
    const summary = screen.getByLabelText('Box summary')
    await waitFor(() => expect(summary).toHaveTextContent('orders[docker][v2][watch]'))
    expect(api.box).toHaveBeenCalledWith('w', 'm')
    expect(within(summary).getByLabelText('Profile')).toHaveValue('watch')
  })

  it('says box agents need a Claude Code Operator when it is another agent', async () => {
    useOperator.setState({ status: status('opencode') })
    select(group(), GROUP)
    render(<Inspector />)
    expect(screen.getByText('Box agents need a Claude Code Operator.')).toBeInTheDocument()
  })
})

describe('A box agent through a save', () => {
  const REGISTRY: NodeTypeInfo[] = [GROUP]
  const wf = (nodes: WfNode[], revision = 0): Workflow => ({
    version: 1, name: 'W', slug: 'w', nodes, edges: [],
    settings: { concurrency: 4, max_iterations_per_node: 20 }, revision,
  })

  beforeEach(async () => {
    vi.mocked(api.nodes).mockResolvedValue(REGISTRY)
    vi.mocked(api.ports).mockResolvedValue({ inputs: [], outputs: [] })
    vi.mocked(api.saveWorkflow).mockImplementation(async (w) => ({ workflow: { ...w, revision: w.revision + 1 }, issues: [] }))
    vi.mocked(api.workflow).mockResolvedValue({ workflow: wf([group({ profile: 'watch', instructions: 'be calm' })]), issues: [] })
    useWorkflow.setState({ openPath: [], openBoxes: {} } as never)
    await useWorkflow.getState().loadRegistry()
    await useWorkflow.getState().open('w')
  })

  it('keeps the agent when another field of the box is saved, and drops it once removed', async () => {
    useWorkflow.getState().setTitle('g1', 'Renamed')
    await useWorkflow.getState().save()
    const sent = vi.mocked(api.saveWorkflow).mock.calls[0][0]
    expect(sent.nodes[0].agent).toEqual({ profile: 'watch', instructions: 'be calm' })
    useWorkflow.getState().setAgent('g1', null)
    await useWorkflow.getState().save()
    const second = vi.mocked(api.saveWorkflow).mock.calls[1][0]
    expect(JSON.parse(JSON.stringify(second)).nodes[0]).not.toHaveProperty('agent')
  })

  it('keeps a local agent change when a save conflict merges a newer document', async () => {
    useWorkflow.getState().setAgent('g1', { profile: 'ops', instructions: '' })
    const remote = wf([group({ profile: 'watch', instructions: 'be calm' }), { ...group(), id: 'g2' }], 5)
    vi.mocked(api.saveWorkflow)
      .mockRejectedValueOnce(new ApiError(409, { workflow: remote }))
    await useWorkflow.getState().save()
    const retried = vi.mocked(api.saveWorkflow).mock.calls[1][0]
    expect(retried.nodes.map((n) => n.id)).toEqual(['g1', 'g2'])
    expect(retried.nodes[0].agent).toEqual({ profile: 'ops', instructions: '' })
  })
})
