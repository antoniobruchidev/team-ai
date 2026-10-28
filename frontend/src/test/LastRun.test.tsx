import { act, cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { nodeLastRun: vi.fn(), nodeHistory: vi.fn(), blob: vi.fn() } }
})

import { api } from '../api/client'
import Inspector from '../components/Inspector'
import { fmtClock } from '../components/runpanel/format'
import { applyEvent, initialRunData, useRun } from '../store/run'
import { useWorkflow } from '../store/workflow'
import type { LastRun, NodeTypeInfo, RunEvent } from '../types'

const info = { name: 'text', family: 'x', title: 'Text', description: '', inputs: [], outputs: [], config_schema: {}, ui: {} } as NodeTypeInfo
const T0 = 1_760_000_000
const lastRun = (extra: Partial<LastRun> = {}): LastRun => ({
  run_id: 'abcdef123', iteration: 2, status: 'completed', started_at: T0, finished_at: T0 + 3,
  inputs: { text: 'in-value' }, outputs: { text: 'out-value' }, error: null,
  logs: [{ ts: T0 + 1, level: 'info', message: 'first line' }, { ts: T0 + 2, level: 'warning', message: 'second line' }],
  tool_calls: [], called_by: null, ...extra,
})

beforeEach(() => {
  vi.mocked(api.nodeLastRun).mockReset().mockResolvedValue(lastRun())
  vi.mocked(api.nodeHistory).mockReset().mockResolvedValue([])
  useRun.setState(initialRunData())
  useWorkflow.setState({
    registry: [info],
    selectedId: 'n1',
    workflow: { slug: 'w', nodes: [
      { id: 'n1', type: 'text', title: 'Fetcher', position: { x: 0, y: 0 }, config: {} },
      { id: 'llm', type: 'text', title: 'Thinker', position: { x: 0, y: 0 }, config: {} },
    ] } as never,
  })
})
afterEach(cleanup)

const openTab = async () => {
  render(<Inspector />)
  await userEvent.click(screen.getByRole('tab', { name: 'Last run' }))
}

describe('Last run tab', () => {
  it('is named Last run and renders log lines with local times, inputs and outputs', async () => {
    await openTab()
    expect(await screen.findByText('first line')).toBeInTheDocument()
    expect(screen.getByText(fmtClock(T0 + 1))).toBeInTheDocument()
    expect(screen.getByText(fmtClock(T0 + 2))).toBeInTheDocument()
    expect(screen.getByText('in-value')).toBeInTheDocument()
    expect(screen.getByText('out-value')).toBeInTheDocument()
    expect(screen.getByText('completed')).toBeInTheDocument()
    expect(api.nodeLastRun).toHaveBeenCalledWith('w', 'n1')
  })

  it('says No runs yet when the node never ran', async () => {
    vi.mocked(api.nodeLastRun).mockResolvedValue(null)
    await openTab()
    expect(await screen.findByText('No runs yet')).toBeInTheDocument()
  })

  it('names the calling LLM and lists tool calls with arguments and results', async () => {
    vi.mocked(api.nodeLastRun).mockResolvedValue(
      lastRun({
        called_by: 'llm',
        tool_calls: [
          { ts: T0 + 1, tool: 'lookup', arguments: { q: 'cats' }, outputs: { text: 'meow' } },
          { ts: T0 + 2, tool: 'broken', arguments: {}, error: 'boom' },
        ],
      }),
    )
    await openTab()
    expect(await screen.findByText('Called as a tool by Thinker')).toBeInTheDocument()
    expect(screen.getByText('lookup')).toBeInTheDocument()
    expect(screen.getByText(/cats/)).toBeInTheDocument()
    expect(screen.getByText(/meow/)).toBeInTheDocument()
    expect(screen.getByText(/boom/)).toBeInTheDocument()
  })

  it('shows the node just selected, not a slower fetch for the previous one', async () => {
    let resolveA: (r: LastRun | null) => void = () => {}
    vi.mocked(api.nodeLastRun).mockImplementation((_slug, id) =>
      id === 'n1' ? new Promise((r) => (resolveA = r)) : Promise.resolve(lastRun({ run_id: 'bbbbbb999' })),
    )
    await openTab()
    await act(async () => useWorkflow.setState({ selectedId: 'llm' }))
    expect(await screen.findByText(/bbbbbb/)).toBeInTheDocument()
    await act(async () => resolveA(lastRun({ run_id: 'aaaaaa111' })))
    expect(screen.queryByText(/aaaaaa/)).toBeNull()
    expect(screen.getByText(/bbbbbb/)).toBeInTheDocument()
  })

  it('shows the error when the fetch fails', async () => {
    vi.mocked(api.nodeLastRun).mockRejectedValue(new Error('server down'))
    await openTab()
    expect(await screen.findByText('server down')).toBeInTheDocument()
  })

  it.each(['node_failed', 'tool_result'] as const)('refetches on %s', async (type) => {
    await openTab()
    await screen.findByText('first line')
    const base = { seq: 1, run_id: 'r', ts: T0, iteration: 3 }
    const events: RunEvent[] =
      type === 'node_failed'
        ? [{ ...base, type, node_id: 'n1', payload: { error: 'x' } }]
        : [
            { ...base, type: 'tool_called', node_id: 'llm', payload: { tool: 't', node_id: 'n1', arguments: {}, iteration: 1 } },
            { ...base, seq: 2, type, node_id: 'llm', payload: { tool: 't', node_id: 'n1', iteration: 1, outputs: {} } },
          ]
    for (const e of events) await act(async () => useRun.setState((s) => applyEvent(s, e, (id) => id)))
    expect(api.nodeLastRun).toHaveBeenCalledTimes(2)
  })

  it('refetches when the selected node finishes in the live run', async () => {
    await openTab()
    await screen.findByText('first line')
    expect(api.nodeLastRun).toHaveBeenCalledTimes(1)
    const e: RunEvent = { seq: 1, run_id: 'r', ts: T0, type: 'node_finished', node_id: 'n1', iteration: 3, payload: { outputs: {} } }
    await act(async () => useRun.setState((s) => applyEvent(s, e, (id) => id)))
    expect(api.nodeLastRun).toHaveBeenCalledTimes(2)
  })
})
