import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../components/settings/SettingsWindow', () => ({ SettingsWindow: () => null }))
vi.mock('../components/Proposals', () => ({ default: () => null }))
vi.mock('../components/Tickets', () => ({ default: () => null }))
vi.mock('../components/SandboxNotice', () => ({ default: () => null }))
vi.mock('../components/WorkflowPicker', () => ({ default: () => null }))

vi.mock('../api/ws', () => ({
  connectRun: vi.fn(() => ({ close: vi.fn() })),
  connectHanded: vi.fn(() => ({ close: vi.fn() })),
}))

import { act } from '@testing-library/react'
import { connectRun } from '../api/ws'
import { api } from '../api/client'
import NodeNotices from '../components/nodes/NodeNotices'
import TopBar from '../components/TopBar'
import { applyEvent, initialRunData, useRun } from '../store/run'
import { useWorkflow } from '../store/workflow'
import type { RunDetail, RunEvent, RunRecord, WfNode } from '../types'

const node: WfNode = { id: 'app1', type: 'app', title: '', position: { x: 0, y: 0 }, config: {} }
const ev = (type: RunEvent['type'], payload: Record<string, unknown> = {}, seq = 1): RunEvent => ({
  seq, run_id: 'r1', ts: seq, type, node_id: 'app1', iteration: 1, payload,
})
const title = (id: string) => id
const record = { id: 'r1', workflow_slug: 'w', status: 'serving' } as unknown as RunRecord

function serve(exposed: unknown = [{ port: 8090, reach: 'machine' }]) {
  let data = { ...initialRunData(), run: record, status: 'serving' as const }
  data = applyEvent(data, ev('node_started', {}, 1), title)
  data = applyEvent(data, ev('service_started', { addresses: { web: 'http://box:9000' }, exposed }, 2), title)
  useRun.setState(data)
}

beforeEach(() => {
  useRun.setState({ ...initialRunData() })
  useWorkflow.setState({ registry: [], issues: [] })
})
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('serving on the canvas', () => {
  it('a service_started event shows the address and a Stop service button', () => {
    serve()
    render(<NodeNotices node={node} info={undefined} />)
    expect(screen.getByText('serving · http://box:9000')).toBeInTheDocument()
    expect(screen.getByText('0 connections from outside')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Stop service' })).toBeInTheDocument()
  })

  it('a service_event leaves the request count to the server, and stop_at shows the minutes left', () => {
    serve()
    let s = useRun.getState()
    s = applyEvent(s, ev('service_event', { port: 'events', value: 1 }, 3), title)
    expect(s.nodes.app1.requests).toBe(0)  // events are not requests: the server counts proxy connections
    useRun.setState({ nodes: { app1: { ...s.nodes.app1, requests: 1, stopAt: new Date(Date.now() + 3 * 60000 - 1000).toISOString() } } })
    render(<NodeNotices node={node} info={undefined} />)
    expect(screen.getByText('1 connection from outside')).toBeInTheDocument()
    expect(screen.getByText('stops in 3 min')).toBeInTheDocument()
  })

  it('a Docker service lists each address once, though its first port is also its `address`', () => {
    let data = { ...initialRunData(), run: record, status: 'serving' as const }
    data = applyEvent(data, ev('node_started', {}, 1), title)
    const addresses = { address: 'http://127.0.0.1:48833', '6333': 'http://127.0.0.1:48833', '6334': 'http://127.0.0.1:36749' }
    data = applyEvent(data, ev('service_started', { addresses, exposed: [] }, 2), title)
    useRun.setState(data)
    render(<NodeNotices node={node} info={undefined} />)
    expect(screen.getByText('serving · http://127.0.0.1:48833 http://127.0.0.1:36749')).toBeInTheDocument()
  })

  it('a node with no exposed port shows no connection count: nothing counts visits to its own address', () => {
    serve([])
    render(<NodeNotices node={node} info={undefined} />)
    expect(screen.getByText('serving · http://box:9000')).toBeInTheDocument()
    expect(screen.queryByText(/connection/)).toBeNull()
  })

  it('a count other than one is plural', () => {
    serve()
    useRun.setState({ nodes: { app1: { ...useRun.getState().nodes.app1, requests: 2 } } })
    render(<NodeNotices node={node} info={undefined} />)
    expect(screen.getByText('2 connections from outside')).toBeInTheDocument()
  })

  it('Stop service calls the API with the run and node', async () => {
    serve()
    const stop = vi.spyOn(api, 'stopService').mockResolvedValue({})
    render(<NodeNotices node={node} info={undefined} />)
    await userEvent.click(screen.getByRole('button', { name: 'Stop service' }))
    expect(stop).toHaveBeenCalledWith('r1', 'app1')
  })

  it('the top bar shows the run as serving and keeps Stop enabled', () => {
    serve()
    useWorkflow.setState({ workflow: { slug: 'w', name: 'W', nodes: [node], edges: [] } as never })
    render(<TopBar />)
    expect(screen.getByText(/run #.*serving/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Stop/ })).toBeEnabled()
  })

  it('a node_finished after service_started keeps the node serving, service_stopped ends it', () => {
    serve()
    let s = applyEvent(useRun.getState(), ev('node_finished', { outputs: {} }, 3), title)
    expect(s.nodes.app1.status).toBe('serving')
    s = applyEvent(s, ev('service_stopped', { reason: 'stopped by you' }, 4), title)
    expect(s.nodes.app1.status).toBe('done')
  })

  it('a run_finished event takes the node out of serving', () => {
    serve()
    const s = applyEvent(useRun.getState(), ev('run_finished', { status: 'stopped' }, 3), title)
    expect(s.status).toBe('stopped')
    expect(s.nodes.app1.status).toBe('idle')
  })
})

const detail = (id: string, requests: number, stopAt: string | null = null, status: RunRecord['status'] = 'serving'): RunDetail => ({
  run: { ...record, id, status },
  events: [
    { ...ev('node_started', {}, 1), run_id: id },
    { ...ev('service_started', { addresses: { web: 'http://box:9000' } }, 2), run_id: id },
  ],
  services: [{ node_id: 'app1', addresses: {}, requests, exposed: [], stop_at: stopAt }],
})
const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
const emit = (e: RunEvent) => act(async () => { (vi.mocked(connectRun).mock.calls.at(-1)![2] as (e: RunEvent) => void)(e) })

describe('serving refresh', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.mocked(connectRun).mockClear()
  })
  afterEach(() => {
    useRun.getState().detach()
    vi.useRealTimers()
  })

  it('attaching to a serving run shows serving with its address and overlays requests and stop_at', async () => {
    const stopAt = new Date(Date.now() + 5 * 60000).toISOString()
    vi.spyOn(api, 'run').mockResolvedValue(detail('r1', 7, stopAt))
    await useRun.getState().attach('r1')
    await tick(0)
    const n = useRun.getState().nodes.app1
    expect(n.status).toBe('serving')
    expect(n.addresses).toEqual({ web: 'http://box:9000' })
    expect(n.requests).toBe(7)
    expect(n.stopAt).toBe(stopAt)
  })

  it('refetches while a node serves, and stops on run_finished', async () => {
    const run = vi.spyOn(api, 'run').mockResolvedValue(detail('r1', 1))
    await useRun.getState().attach('r1')
    await tick(0)
    run.mockClear()
    run.mockResolvedValue(detail('r1', 9))
    await tick(5000)
    expect(run).toHaveBeenCalledTimes(1)
    expect(useRun.getState().nodes.app1.requests).toBe(9)
    run.mockResolvedValue(detail('r1', 9, null, 'stopped'))
    await emit({ ...ev('run_finished', { status: 'stopped' }, 5), run_id: 'r1' })
    await tick(0)
    run.mockClear()
    await tick(20000)
    expect(run).not.toHaveBeenCalled()
  })

  it('stops refetching on detach', async () => {
    const run = vi.spyOn(api, 'run').mockResolvedValue(detail('r1', 1))
    await useRun.getState().attach('r1')
    await tick(0)
    useRun.getState().detach()
    run.mockClear()
    await tick(20000)
    expect(run).not.toHaveBeenCalled()
  })

  it("a stale refresh of run A finishing after run B attached does not stop B's refetch", async () => {
    let release!: (d: RunDetail) => void
    const run = vi.spyOn(api, 'run').mockResolvedValue(detail('rA', 1))
    await useRun.getState().attach('rA')
    await tick(0)
    run.mockImplementationOnce(() => new Promise<RunDetail>((r) => { release = r })) // A's tick refresh hangs
    await tick(5000)
    run.mockResolvedValue(detail('rB', 2))
    await useRun.getState().attach('rB')
    await tick(0)
    release(detail('rA', 3)) // A's chain settles now
    await tick(0)
    run.mockClear()
    await tick(5000)
    expect(run).toHaveBeenCalledWith('rB')
  })
})

describe('Stop service button state', () => {
  it('shows the error on the node, disables while in flight, and clears the error on success', async () => {
    serve()
    let finish!: () => void
    const stop = vi.spyOn(api, 'stopService').mockRejectedValueOnce(new Error('no such service'))
    render(<NodeNotices node={node} info={undefined} />)
    await userEvent.click(screen.getByRole('button', { name: 'Stop service' }))
    expect(await screen.findByText('no such service')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Stop service' })).toBeEnabled()

    stop.mockImplementationOnce(() => new Promise((r) => { finish = () => r({}) }))
    await userEvent.click(screen.getByRole('button', { name: 'Stop service' }))
    expect(screen.getByRole('button', { name: 'stopping…' })).toBeDisabled()
    await act(async () => finish())
    expect(screen.queryByText('no such service')).toBeNull()
    expect(screen.getByRole('button', { name: 'stopping…' })).toBeDisabled() // until service_stopped
    act(() => useRun.setState((s) => ({ nodes: { app1: { ...s.nodes.app1, status: 'done' } } })))
    act(() => useRun.setState((s) => ({ nodes: { app1: { ...s.nodes.app1, status: 'serving' } } })))
    expect(screen.getByRole('button', { name: 'Stop service' })).toBeEnabled()
  })
})

describe('why a run ended, in the top bar', () => {
  const finished = (events: RunEvent[]) => {
    let data = { ...initialRunData(), run: { ...record, status: 'running', started_at: 0, finished_at: 9 } as RunRecord,
      status: 'running' as const }
    for (const e of events) data = applyEvent(data, e, (id) => (id === 'app1' ? 'App' : id))
    useRun.setState(data)
  }

  it('a failed run shows the first node failure', () => {
    finished([
      ev('node_started', {}, 1),
      ev('node_failed', { error: 'port 8090 is already in use on this machine' }, 2),
      { ...ev('node_failed', { error: 'later failure' }, 3), node_id: 'b' },
      { ...ev('run_finished', { status: 'failed' }, 4), node_id: null },
    ])
    render(<TopBar />)
    expect(screen.getByText('App: port 8090 is already in use on this machine')).toBeInTheDocument()
  })

  it('a stopped run shows its stop reason', () => {
    finished([
      ev('node_started', {}, 1),
      { ...ev('run_finished', { status: 'stopped', reason: 'the service was stopped from outside TeamAI (signal SIGTERM)' }, 2),
        node_id: null },
    ])
    render(<TopBar />)
    expect(screen.getByText('the service was stopped from outside TeamAI (signal SIGTERM)')).toBeInTheDocument()
  })

  it('a completed run shows no reason', () => {
    finished([ev('node_failed', { error: 'boom' }, 1), { ...ev('run_finished', { status: 'completed' }, 2), node_id: null }])
    render(<TopBar />)
    expect(screen.queryByText(/boom/)).toBeNull()
  })
})
