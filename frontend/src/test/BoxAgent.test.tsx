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
import { useWorkflow, withoutAgents } from '../store/workflow'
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

/** A group with an agent holding a group whose inner box has one too. */
const nested = (): WfNode => {
  const innerBox = { ...group({ profile: 'ops', instructions: '' }), id: 'deep' }
  const middle = { ...group({ profile: 'ops', instructions: 'x' }), id: 'inner', config: { ...inner, nodes: [innerBox] } }
  return { ...group({ profile: 'watch', instructions: '' }), config: { ...inner, nodes: [middle] } }
}
const hasAgent = (n: WfNode): boolean =>
  'agent' in n || (Array.isArray(n.config.nodes) && (n.config.nodes as WfNode[]).some(hasAgent))

beforeEach(() => {
  for (const f of Object.values(api)) vi.mocked(f).mockReset()
  vi.mocked(api.secrets).mockResolvedValue({ secrets: [] } as never)
  vi.mocked(api.library).mockResolvedValue([])
  vi.mocked(api.agentProfiles).mockResolvedValue([
    { name: 'watch', actions: [], tools: [] },
    { name: 'ops', actions: ['restart_service'], tools: [] },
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

  it('counts the instructions against their 4000 limit', async () => {
    select(group({ profile: 'watch', instructions: 'be calm' }), GROUP)
    render(<Inspector />)
    expect(screen.getByText('7/4000')).toBeInTheDocument()
    expect(screen.getByLabelText('Instructions')).toHaveAttribute('maxLength', '4000')
  })

  it("the Inspector's Duplicate copies a box with no agent, on it or inside it", async () => {
    vi.mocked(api.ports).mockResolvedValue({ inputs: [], outputs: [] })
    select(nested(), GROUP)
    render(<Inspector />)
    await userEvent.click(screen.getByRole('button', { name: 'Duplicate' }))
    const [orig, copy] = useWorkflow.getState().workflow!.nodes
    expect(orig.agent).toEqual({ profile: 'watch', instructions: '' })
    expect(hasAgent(copy)).toBe(false)
    expect((copy.config.nodes as WfNode[])[0].id).toBe('inner')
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

  it('the canvas Duplicate copies a box with no agent, on it or inside it', async () => {
    vi.mocked(api.workflow).mockResolvedValue({ workflow: wf([nested()]), issues: [] })
    await useWorkflow.getState().open('w')
    const id = useWorkflow.getState().duplicateNode('g1')!
    const copy = useWorkflow.getState().workflow!.nodes.find((n) => n.id === id)!
    expect(hasAgent(copy)).toBe(false)
    expect(hasAgent(useWorkflow.getState().workflow!.nodes[0])).toBe(true)
    expect(withoutAgents(nested()).config).toEqual(withoutAgents(copy).config)
  })

  it('shows a save refused in words, and does not resend it until the next edit', async () => {
    vi.mocked(api.saveWorkflow).mockRejectedValue(new ApiError(400, 'unknown profile: watch'))
    useWorkflow.getState().setAgent('g1', { profile: 'nope', instructions: '' })
    await useWorkflow.getState().save()
    expect(useWorkflow.getState().issues.map((i) => i.message)).toContain('Not saved: unknown profile: watch')
    expect(useWorkflow.getState().dirty).toBe(true)
    await new Promise((r) => setTimeout(r, 700)) // past the save debounce
    expect(api.saveWorkflow).toHaveBeenCalledTimes(1)
    vi.mocked(api.saveWorkflow).mockRejectedValue(new ApiError(403, "a box's agent is the owner's"))
    await useWorkflow.getState().save()
    expect(useWorkflow.getState().issues.map((i) => i.message)).toEqual(["Not saved: a box's agent is the owner's"])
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

describe('The agent of a box inside an open group', () => {
  const wf = (nodes: WfNode[]): Workflow => ({
    version: 1, name: 'W', slug: 'w', nodes, edges: [],
    settings: { concurrency: 4, max_iterations_per_node: 20 }, revision: 0,
  })
  const boxData = (node: WfNode, key: string) => ({
    node: key, type: node.type, title: node.title, published: false, registry_name: null,
    agent: node.agent ?? null, optional: [], graph: node.config,
  })

  /** g1 (agent watch) › inner (agent ops, instructions x) › deep (agent ops), opened down to `path`. */
  const openAt = (path: string[], selected: string) => {
    const top = nested()
    const middle = (top.config.nodes as WfNode[])[0]
    const boxes: Record<string, unknown> = { g1: boxData(top, 'g1') }
    if (path.length > 1) boxes['g1.inner'] = boxData(middle, 'g1.inner')
    useWorkflow.setState({
      registry: [GROUP], workflow: wf([top]), openPath: path, openBoxes: boxes as never, selectedId: selected,
      portsByNode: {}, dirty: false,
    } as never)
  }
  const saved = () => useWorkflow.getState().workflow!.nodes[0]
  const at = (n: WfNode, ...ids: string[]): WfNode =>
    ids.reduce((x, id) => (x.config.nodes as WfNode[]).find((c) => c.id === id)!, n)

  beforeEach(() => {
    vi.mocked(api.saveWorkflow).mockImplementation(async (w) => ({ workflow: { ...w, revision: w.revision + 1 }, issues: [] }))
    vi.mocked(api.ports).mockResolvedValue({ inputs: [], outputs: [] })
  })

  it('shows the inner box agent read-only, and Remove agent takes it out of the saved workflow', async () => {
    openAt(['g1'], 'g1.inner')
    render(<Inspector />)
    const section = within(screen.getByRole('group', { name: 'Agent' }))
    expect(section.getByText('ops')).toBeInTheDocument()
    expect(section.getByText('x')).toBeInTheDocument()
    expect(section.queryByRole('combobox')).toBeNull()
    await userEvent.click(section.getByRole('button', { name: 'Remove agent' }))
    expect('agent' in at(saved(), 'inner')).toBe(false)
    expect(saved().agent).toEqual({ profile: 'watch', instructions: '' }) // the open box keeps its own
    expect(at(saved(), 'inner', 'deep').agent).toEqual({ profile: 'ops', instructions: '' })
    expect(useWorkflow.getState().dirty).toBe(true)
    await useWorkflow.getState().save()
    const sent = JSON.parse(JSON.stringify(vi.mocked(api.saveWorkflow).mock.calls[0][0])) as Workflow
    expect(at(sent.nodes[0], 'inner')).not.toHaveProperty('agent')
    expect(await screen.findByText('No agent')).toBeInTheDocument()
  })

  it('removes the agent of a box two groups deep', async () => {
    openAt(['g1', 'inner'], 'g1.inner.deep')
    render(<Inspector />)
    const section = within(screen.getByRole('group', { name: 'Agent' }))
    await userEvent.click(section.getByRole('button', { name: 'Remove agent' }))
    expect('agent' in at(saved(), 'inner', 'deep')).toBe(false)
    expect(at(saved(), 'inner').agent).toEqual({ profile: 'ops', instructions: 'x' })
  })

  it('says No agent for an inner box without one, and nothing for a node that is not a box', () => {
    const top = { ...group(), config: { ...inner, nodes: [{ ...group(), id: 'plain' },
      { id: 't', type: 'text', title: '', position: { x: 0, y: 0 }, config: {} }] } }
    useWorkflow.setState({
      registry: [GROUP], workflow: wf([top]), openPath: ['g1'], openBoxes: { g1: boxData(top, 'g1') } as never,
      selectedId: 'g1.plain', portsByNode: {},
    } as never)
    render(<Inspector />)
    const section = within(screen.getByRole('group', { name: 'Agent' }))
    expect(section.getByText('No agent')).toBeInTheDocument()
    expect(section.queryByRole('button', { name: 'Remove agent' })).toBeNull()
    cleanup()
    useWorkflow.setState({ selectedId: 'g1.t' } as never)
    render(<Inspector />)
    expect(screen.queryByRole('group', { name: 'Agent' })).toBeNull()
  })
})

describe('retypeNode and the agent', () => {
  it('drops the agent when the new type is not a box, and keeps it for a box', () => {
    const TEXT: NodeTypeInfo = { ...GROUP, name: 'text', family: 'basic', title: 'Text', config_schema: { type: 'object', properties: {} } }
    useWorkflow.setState({
      registry: [GROUP, MASTER, TEXT], openPath: [], portsByNode: {}, issues: [],
      workflow: { slug: 'w', nodes: [group({ profile: 'watch', instructions: '' })], edges: [] } as never,
    } as never)
    useWorkflow.getState().retypeNode('g1', 'lib:orders@2', {})
    expect(current().agent).toEqual({ profile: 'watch', instructions: '' })
    useWorkflow.getState().retypeNode('g1', 'text', {})
    expect(current().type).toBe('text')
    expect('agent' in current()).toBe(false)
  })
})
