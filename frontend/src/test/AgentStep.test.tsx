import { ReactFlowProvider } from '@xyflow/react'
import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: {
      secrets: vi.fn(), library: vi.fn(), nodeLastRun: vi.fn(), nodeHistory: vi.fn(), agentProfiles: vi.fn(),
      operator: vi.fn(), nodes: vi.fn(), ports: vi.fn(),
    },
  }
})
vi.mock('../api/ws', () => ({ connectWorkflow: vi.fn(() => ({ close: vi.fn() })) }))

import { api } from '../api/client'
import HumanInputDialog from '../components/HumanInputDialog'
import Inspector from '../components/Inspector'
import BaseNode from '../components/nodes/BaseNode'
import { applyEvent, initialRunData, useRun, type RunData } from '../store/run'
import { useWorkflow } from '../store/workflow'
import type { EventType, NodeTypeInfo, RunEvent, WfNode } from '../types'

const INFO: NodeTypeInfo = {
  name: 'agent_step', family: 'agent', title: 'Agent step', description: '',
  inputs: [], outputs: [], ui: { color: '#b48cf0' }, library: null,
  config_schema: {
    type: 'object',
    properties: {
      instructions: { type: 'string', title: 'Instructions' },
      profile: { type: 'string', title: 'profile' },
      inputs: { type: 'array', items: { type: 'string' }, title: 'inputs' },
      output: { enum: ['text', 'json'], title: 'output' },
      schema: { type: 'object', title: 'schema' },
    },
  },
}
const step = (config: Record<string, unknown> = {}): WfNode => ({
  id: 's1', type: 'agent_step', title: 'Judge', position: { x: 0, y: 0 }, config: { output: 'text', ...config },
})

let seq = 0
const ev = (type: EventType, nodeId: string, payload: Record<string, unknown> = {}): RunEvent => {
  seq += 1
  return { seq, run_id: 'r', ts: 1_760_000_000 + seq, type, node_id: nodeId, iteration: 1, payload }
}
const play = (...events: RunEvent[]): RunData =>
  events.reduce((s, e) => applyEvent(s, e, (id) => id), initialRunData())

function select(node: WfNode) {
  useWorkflow.setState({
    registry: [INFO], selectedId: node.id, openPath: [], portsByNode: {},
    workflow: { slug: 'w', nodes: [node], edges: [] } as never,
  } as never)
}

beforeEach(() => {
  vi.mocked(api.agentProfiles).mockReset()
  vi.mocked(api.agentProfiles).mockResolvedValue([{ name: 'reviewer', actions: [], tools: [] }])
  vi.mocked(api.operator).mockResolvedValue({} as never)
  useRun.setState(initialRunData())
})
afterEach(cleanup)

describe('agent step run events', () => {
  it('agent_step_waiting waits the node without a pending input; answered runs it again', () => {
    const waiting = play(ev('run_started', ''), ev('node_started', 's1'), ev('agent_step_waiting', 's1', { profile: 'reviewer' }))
    expect(waiting.nodes.s1.status).toBe('waiting')
    expect(waiting.pendingInputs).toEqual([])
    expect(waiting.status).toBe('running')
    const answered = applyEvent(waiting, ev('agent_step_answered', 's1'), (id) => id)
    expect(answered.nodes.s1.status).toBe('running')
  })
})

describe('agent step card', () => {
  const card = () =>
    render(
      <ReactFlowProvider>
        <BaseNode {...({ id: 's1', data: { node: step(), info: INFO, ports: { inputs: [], outputs: [] } }, selected: false } as unknown as Parameters<typeof BaseNode>[0])} />
      </ReactFlowProvider>,
    )

  it('says it waits for its agent only while waiting', () => {
    card()
    expect(screen.queryByText('waiting for its agent')).toBeNull()
    act(() => useRun.setState(play(ev('node_started', 's1'), ev('agent_step_waiting', 's1'))))
    expect(screen.getByText('waiting for its agent')).toBeInTheDocument()
    act(() => useRun.setState(play(ev('node_started', 's1'), ev('agent_step_waiting', 's1'), ev('agent_step_answered', 's1'))))
    expect(screen.queryByText('waiting for its agent')).toBeNull()
  })

  it('never opens the Human input dialog', () => {
    useWorkflow.setState({ workflow: { slug: 'w', nodes: [step()], edges: [] } as never } as never)
    render(<HumanInputDialog />)
    act(() => useRun.setState(play(ev('node_started', 's1'), ev('agent_step_waiting', 's1'))))
    expect(screen.queryByRole('dialog', { name: 'Human input' })).toBeNull()
  })
})

describe('agent step in the Inspector', () => {
  it('profile is a select of the profiles plus none, and sets the config', async () => {
    select(step())
    render(<Inspector />)
    const profile = await screen.findByLabelText('Profile')
    await waitFor(() => expect(screen.getByRole('option', { name: 'reviewer' })).toBeInTheDocument())
    expect([...(profile as HTMLSelectElement).options].map((o) => o.text)).toEqual(['none', 'reviewer'])
    await userEvent.selectOptions(profile, 'reviewer')
    expect(useWorkflow.getState().workflow!.nodes[0].config.profile).toBe('reviewer')
  })

  it('output is text or json, and the schema shows only for json', async () => {
    select(step())
    render(<Inspector />)
    const output = await screen.findByLabelText('Output')
    expect([...(output as HTMLSelectElement).options].map((o) => o.text)).toEqual(['text', 'json'])
    expect(screen.queryByText('Schema')).toBeNull()
    await userEvent.selectOptions(output, 'json')
    expect(useWorkflow.getState().workflow!.nodes[0].config.output).toBe('json')
    expect(await screen.findByText('Schema')).toBeInTheDocument()
  })

  it('the other fields stay in the generic form, not duplicated', async () => {
    select(step())
    render(<Inspector />)
    await screen.findByLabelText('Profile')
    expect(screen.getAllByText('Instructions')).toHaveLength(1)
    expect(screen.getAllByText(/^profile$/i)).toHaveLength(1)
  })
})
