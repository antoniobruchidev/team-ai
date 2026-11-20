import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../components/settings/SettingsWindow', () => ({ SettingsWindow: () => null }))
vi.mock('../components/Proposals', () => ({ default: () => null }))
vi.mock('../components/Tickets', () => ({ default: () => null }))
vi.mock('../components/SandboxNotice', () => ({ default: () => null }))
vi.mock('../components/WorkflowPicker', () => ({ default: () => null }))

import { api } from '../api/client'
import NodeNotices from '../components/nodes/NodeNotices'
import TopBar from '../components/TopBar'
import { applyEvent, initialRunData, useRun } from '../store/run'
import { useWorkflow } from '../store/workflow'
import type { RunEvent, RunRecord, WfNode } from '../types'

const node: WfNode = { id: 'app1', type: 'app', title: '', position: { x: 0, y: 0 }, config: {} }
const ev = (type: RunEvent['type'], payload: Record<string, unknown> = {}, seq = 1): RunEvent => ({
  seq, run_id: 'r1', ts: seq, type, node_id: 'app1', iteration: 1, payload,
})
const title = (id: string) => id
const record = { id: 'r1', workflow_slug: 'w', status: 'serving' } as unknown as RunRecord

function serve() {
  let data = { ...initialRunData(), run: record, status: 'serving' as const }
  data = applyEvent(data, ev('node_started', {}, 1), title)
  data = applyEvent(data, ev('service_started', { addresses: { web: 'http://box:9000' } }, 2), title)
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
    expect(screen.getByText('0 requests')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Stop service' })).toBeInTheDocument()
  })

  it('service_event counts requests and stop_at shows the minutes left', () => {
    serve()
    let s = useRun.getState()
    s = applyEvent(s, ev('service_event', { port: 'events', value: 1 }, 3), title)
    useRun.setState({ nodes: { app1: { ...s.nodes.app1, stopAt: new Date(Date.now() + 3 * 60000 - 1000).toISOString() } } })
    render(<NodeNotices node={node} info={undefined} />)
    expect(screen.getByText('1 requests')).toBeInTheDocument()
    expect(screen.getByText('stops in 3 min')).toBeInTheDocument()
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
