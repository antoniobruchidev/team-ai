import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: { operator: vi.fn(), startOperator: vi.fn(), stopOperator: vi.fn(), setOperatorMode: vi.fn() },
  }
})

import { api } from '../api/client'
import { useOperator } from '../store/operator'
import type { OperatorStatus } from '../types'

const status = (patch: Partial<OperatorStatus> = {}): OperatorStatus => ({
  mode: 'edit',
  wake_on_run_end: false,
  state: 'stopped',
  pid: null,
  session_id: null,
  started_at: null,
  pending_wakes: 0,
  ...patch,
})

beforeEach(() => {
  vi.mocked(api.operator).mockReset().mockResolvedValue(status())
  useOperator.setState({ status: null, error: null, paneOpen: false })
})
afterEach(() => {
  useOperator.getState().stopPolling()
  vi.useRealTimers()
})

describe('useOperator', () => {
  it('start calls the api and reloads status', async () => {
    vi.mocked(api.startOperator).mockResolvedValue(status({ state: 'starting' }))
    vi.mocked(api.operator).mockResolvedValue(status({ state: 'idle', pid: 7 }))
    await useOperator.getState().start('wf')
    expect(api.startOperator).toHaveBeenCalledWith('wf')
    expect(api.operator).toHaveBeenCalledWith('wf')
    expect(useOperator.getState().status?.state).toBe('idle')
    expect(useOperator.getState().paneOpen).toBe(true) // start opens the terminal
  })

  it('start does not open the pane when the api fails', async () => {
    vi.mocked(api.startOperator).mockRejectedValue(new Error('boom'))
    await useOperator.getState().start('wf')
    expect(useOperator.getState().paneOpen).toBe(false)
    expect(useOperator.getState().error).toBe('boom')
  })

  it('setMode to monitor updates status.mode', async () => {
    useOperator.setState({ status: status() })
    vi.mocked(api.setOperatorMode).mockResolvedValue(status({ mode: 'monitor' }))
    await useOperator.getState().setMode('wf', 'monitor')
    expect(api.setOperatorMode).toHaveBeenCalledWith('wf', 'monitor')
    expect(useOperator.getState().status?.mode).toBe('monitor')
  })

  it('records an error when load fails', async () => {
    vi.mocked(api.operator).mockRejectedValue(new Error('boom'))
    await useOperator.getState().load('wf')
    expect(useOperator.getState().error).toBe('boom')
  })

  it('polls api.operator every 3000 ms until stopped', async () => {
    vi.useFakeTimers()
    useOperator.getState().startPolling('wf')
    await vi.advanceTimersByTimeAsync(3000)
    expect(api.operator).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(6000)
    expect(api.operator).toHaveBeenCalledTimes(3)
    useOperator.getState().stopPolling()
    await vi.advanceTimersByTimeAsync(9000)
    expect(api.operator).toHaveBeenCalledTimes(3)
  })

  it('togglePane flips paneOpen', () => {
    useOperator.getState().togglePane()
    expect(useOperator.getState().paneOpen).toBe(true)
  })
})
