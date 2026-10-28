import { ReactFlowProvider } from '@xyflow/react'
import { act, cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { nodes: vi.fn(), ports: vi.fn(), workflow: vi.fn(), saveWorkflow: vi.fn(), blob: vi.fn() } }
})
vi.mock('../api/ws', () => ({ connectWorkflow: vi.fn(() => ({ close: vi.fn() })) }))

import { api } from '../api/client'
import BaseNode from '../components/nodes/BaseNode'
import TimelineTab from '../components/runpanel/TimelineTab'
import { toFlowEdges } from '../store/flow'
import { applyEvent, initialRunData, useRun } from '../store/run'
import { isValidToolConnection, useWorkflow } from '../store/workflow'
import type { EventType, NodeTypeInfo, PortInfo, RunEvent, Workflow } from '../types'

const port = (name: string, type: string, required = true): PortInfo => ({ name, type, required, many: false })
const type = (name: string, extra: Partial<NodeTypeInfo> = {}): NodeTypeInfo => ({
  name, family: 'x', title: name, description: '', inputs: [port('text', 'text')], outputs: [port('text', 'text')],
  config_schema: {}, ui: { color: '#fff' }, ...extra,
})
const REGISTRY = [
  type('goal', { inputs: [] }),
  type('operator', { inputs: [] }),
  type('llm_call', { accepts_tools: true }),
  type('text'),
]
const wfNode = (id: string, t: string) => ({ id, type: t, title: '', position: { x: 0, y: 0 }, config: {} })
const workflow = (): Workflow => ({
  version: 1, name: 'W', slug: 'w',
  nodes: [wfNode('goal', 'goal'), wfNode('op', 'operator'), wfNode('llm', 'llm_call'), wfNode('llm2', 'llm_call'), wfNode('txt', 'text')],
  edges: [], settings: { concurrency: 4, max_iterations_per_node: 20 }, revision: 0,
})
const tool = (source: string, target: string) => ({ source, source_port: 'tool', target, target_port: 'tools' })

beforeEach(() => {
  vi.mocked(api.ports).mockImplementation(async (t) => {
    const r = REGISTRY.find((x) => x.name === t)!
    return { inputs: r.inputs, outputs: r.outputs }
  })
  useWorkflow.setState({ ...useWorkflow.getInitialState(), registry: REGISTRY, workflow: workflow() })
  useRun.setState({ ...initialRunData(), timeline: [] })
})
afterEach(cleanup)

describe('tool edges', () => {
  it('connecting tool to tools makes a tool edge', () => {
    expect(useWorkflow.getState().connect(tool('txt', 'llm'))).toBe(true)
    const [edge] = useWorkflow.getState().workflow!.edges
    expect(edge).toMatchObject({ kind: 'tool', source: 'txt', source_port: 'tool', target: 'llm', target_port: 'tools' })
  })

  it('refuses a tool handle on a data port and a data handle on the tools port', () => {
    const s = useWorkflow.getState()
    expect(s.connect({ source: 'txt', source_port: 'tool', target: 'llm', target_port: 'text' })).toBe(false)
    expect(s.connect({ source: 'txt', source_port: 'text', target: 'llm', target_port: 'tools' })).toBe(false)
    expect(useWorkflow.getState().workflow!.edges).toHaveLength(0)
  })

  it('refuses goal and operator as tools, a target that takes no tools, and a node as its own tool', () => {
    const s = useWorkflow.getState()
    expect(s.connect(tool('goal', 'llm'))).toBe(false)
    expect(s.connect(tool('op', 'llm'))).toBe(false)
    expect(s.connect(tool('llm', 'txt'))).toBe(false)
    expect(s.connect(tool('llm', 'llm'))).toBe(false)
  })

  it('refuses a tool edge that would close a cycle, and a duplicate', () => {
    const s = useWorkflow.getState()
    expect(s.connect(tool('llm2', 'llm'))).toBe(true)
    expect(s.connect(tool('llm2', 'llm'))).toBe(false)
    expect(s.connect(tool('llm', 'llm2'))).toBe(false)
  })

  it('a tool edge is drawn dashed and survives a ports refresh', async () => {
    useWorkflow.getState().connect(tool('txt', 'llm'))
    const [flowEdge] = toFlowEdges(useWorkflow.getState().workflow)
    expect(flowEdge).toMatchObject({ sourceHandle: 'tool', targetHandle: 'tools', className: 'edge-tool' })
    useWorkflow.getState().updateConfig('llm', { k: 1 })
    await new Promise((r) => setTimeout(r, 400))
    expect(useWorkflow.getState().workflow!.edges).toHaveLength(1)
  })

  it('a tool edge cannot be toggled into a back edge', () => {
    useWorkflow.getState().connect(tool('txt', 'llm'))
    const id = useWorkflow.getState().workflow!.edges[0].id
    useWorkflow.getState().toggleBack(id)
    expect(useWorkflow.getState().workflow!.edges[0].back).toBe(false)
  })
})

describe('node card tool handles', () => {
  const card = (id: string, t: string) => {
    const info = REGISTRY.find((x) => x.name === t)
    const data = { node: wfNode(id, t), info, ports: { inputs: info!.inputs, outputs: info!.outputs } }
    render(
      <ReactFlowProvider>
        <BaseNode {...({ id, data, selected: false } as unknown as Parameters<typeof BaseNode>[0])} />
      </ReactFlowProvider>,
    )
  }
  const handleIds = () => [...document.querySelectorAll('.react-flow__handle')].map((h) => h.getAttribute('data-handleid'))

  it('a text card offers an "as tool" source handle and no tools target', () => {
    card('txt', 'text')
    expect(screen.getByText('as tool')).toBeInTheDocument()
    expect(handleIds()).toContain('tool')
    expect(handleIds()).not.toContain('tools')
  })

  it('goal and operator cards have no tool handle', () => {
    card('goal', 'goal')
    expect(handleIds()).not.toContain('tool')
    cleanup()
    card('op', 'operator')
    expect(handleIds()).not.toContain('tool')
  })

  it('an llm_call card has both the tool source and the tools target', () => {
    card('llm', 'llm_call')
    expect(handleIds()).toEqual(expect.arrayContaining(['tool', 'tools']))
  })
})

let seq = 0
function ev(t: EventType, nodeId: string, iteration: number, payload: Record<string, unknown>): RunEvent {
  seq += 1
  return { seq, run_id: 'r1', ts: 1_760_000_000 + seq, type: t, node_id: nodeId, iteration, payload }
}
const feed = (e: RunEvent) => act(() => useRun.setState((s) => applyEvent(s, e, (id) => id)))

describe('isValidConnection', () => {
  it('lets tool join tools and data join data, in either drag direction', () => {
    const c = (sourceHandle: string, targetHandle: string) => ({ source: 'a', target: 'b', sourceHandle, targetHandle })
    expect(isValidToolConnection(c('tool', 'tools'))).toBe(true)
    expect(isValidToolConnection(c('text', 'text'))).toBe(true)
    expect(isValidToolConnection(c('tool', 'text'))).toBe(false)
    expect(isValidToolConnection(c('text', 'tools'))).toBe(false)
  })
})

describe('timeline tool calls', () => {
  it('shows a call live under the running LLM step, waiting, with its approval note', async () => {
    await feed(ev('node_started', 'llm', 1, {}))
    await feed(ev('tool_called', 'llm', 1, { tool: 'lookup', node_id: 'txt', arguments: { q: 'cats' }, iteration: 1 }))
    await feed(ev('write_approval_requested', 'txt', 1, { approval_id: 4, inputs: {} }))
    render(<TimelineTab />)
    const rows = [...document.querySelectorAll('tbody tr')]
    expect(rows[0]).toHaveTextContent('llm')
    expect(rows[0]).toHaveTextContent('running')
    expect(screen.getByText('lookup').closest('tr')).toHaveTextContent('waiting…')
    expect(screen.getByText(/write approval requested/)).toBeInTheDocument()
    await feed(ev('tool_result', 'llm', 1, { tool: 'lookup', node_id: 'txt', iteration: 1, outputs: { text: 'meow' } }))
    await feed(ev('node_finished', 'llm', 1, { outputs: {} }))
    expect(document.querySelectorAll('tbody tr')[0]).toHaveTextContent('done') // the provisional row became the real one
    expect(screen.getAllByText('lookup')).toHaveLength(1)
  })

  it('a stopped run keeps the step row and its calls, an unanswered call says stopped', async () => {
    await feed(ev('node_started', 'llm', 1, {}))
    await feed(ev('tool_called', 'llm', 1, { tool: 'lookup', node_id: 'txt', arguments: {}, iteration: 1 }))
    await feed(ev('run_finished', 'llm', 1, { status: 'stopped' }))
    render(<TimelineTab />)
    expect(document.querySelectorAll('tbody tr')[0]).toHaveTextContent('stopped')
    const call = screen.getByText('lookup').closest('tr')!
    expect(call).toHaveTextContent('stopped')
    expect(call).not.toHaveTextContent('waiting…')
  })

  it('pairs results with the oldest open call to the same tool node', async () => {
    await feed(ev('tool_called', 'llm', 1, { tool: 'lookup', node_id: 'txt', arguments: { q: 'first' }, iteration: 1 }))
    await feed(ev('tool_called', 'llm', 1, { tool: 'lookup', node_id: 'txt', arguments: { q: 'second' }, iteration: 2 }))
    await feed(ev('tool_result', 'llm', 1, { tool: 'lookup', node_id: 'txt', iteration: 1, outputs: { text: 'one' } }))
    const [a, b] = useRun.getState().toolCalls
    expect([a.done, b.done]).toEqual([true, false])
  })

  it('caps tool calls and notes', async () => {
    for (let i = 0; i < 2100; i++) {
      await act(async () => useRun.setState((s) => applyEvent(s, ev('tool_called', 'llm', 1, { tool: 't', node_id: 'txt', arguments: {}, iteration: i }), (id) => id)))
    }
    expect(useRun.getState().toolCalls.length).toBeLessThanOrEqual(2000)
  })

  it('nests tool_called/tool_result and the tool node own log under the LLM step', async () => {
    await feed(ev('node_started', 'llm', 1, {}))
    await feed(ev('tool_called', 'llm', 1, { tool: 'lookup', node_id: 'txt', arguments: { q: 'cats' }, iteration: 1 }))
    await feed(ev('log', 'txt', 1, { level: 'info', message: 'looking up cats' }))
    await feed(ev('tool_result', 'llm', 1, { tool: 'lookup', node_id: 'txt', iteration: 1, outputs: { text: 'meow' } }))
    await feed(ev('log', 'txt', 2, { level: 'info', message: 'unrelated later log' }))
    await feed(ev('node_finished', 'llm', 1, { outputs: { text: 'done' } }))
    render(<TimelineTab />)
    const call = screen.getByText('lookup').closest('tr')!
    expect(call).toHaveClass('rp-tool-row')
    expect(call).toHaveTextContent('cats')
    expect(call).toHaveTextContent('meow')
    expect(screen.getByText(/looking up cats/).closest('tr')).toHaveClass('rp-tool-row')
    expect(screen.queryByText(/unrelated later log/)).toBeNull()
    const rows = [...document.querySelectorAll('tbody tr')]
    expect(rows[0]).not.toHaveClass('rp-tool-row') // the LLM step comes first, its calls follow
    expect(rows[0]).toHaveTextContent('llm')
  })

  it('shows a failed tool call with its error', async () => {
    await feed(ev('tool_called', 'llm', 1, { tool: 'lookup', node_id: 'txt', arguments: {}, iteration: 1 }))
    await feed(ev('tool_result', 'llm', 1, { tool: 'lookup', node_id: 'txt', iteration: 1, error: 'boom' }))
    await feed(ev('node_finished', 'llm', 1, { outputs: {} }))
    render(<TimelineTab />)
    expect(screen.getByText('lookup').closest('tr')).toHaveTextContent('boom')
  })
})

