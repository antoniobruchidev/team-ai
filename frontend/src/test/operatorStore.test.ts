import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: { operator: vi.fn(), startOperator: vi.fn(), stopOperator: vi.fn(), setOperatorMode: vi.fn(), setOperatorAgent: vi.fn(), acknowledge: vi.fn() },
  }
})

import { api } from '../api/client'
import { NO_OS_USER_NOTE, modeLimit, useOperator } from '../store/operator'
import { useRun } from '../store/run'
import type { OperatorStatus } from '../types'

const status = (patch: Partial<OperatorStatus> = {}): OperatorStatus => ({
  agent: 'claude_code',
  model: '',
  has_menus: true,
  mode: 'edit',
  wake_on_run_end: false,
  state: 'stopped',
  pid: null,
  session_id: null,
  started_at: null,
  pending_wakes: 0,
  open_escalations: 0,
  os_user: null,
  runs_as: null,
  cap_usd: 5,
  ...patch,
})

beforeEach(() => {
  vi.mocked(api.operator).mockReset().mockResolvedValue(status())
  useOperator.setState({ status: null, error: null, errorFromPoll: false, paneOpen: false })
})
afterEach(() => {
  useOperator.getState().stopPolling()
  vi.useRealTimers()
})

describe('useOperator', () => {
  it('setAgent stores the answered status and reports success', async () => {
    vi.mocked(api.setOperatorAgent).mockResolvedValue(status({ agent: 'opencode', model: 'a/b', has_menus: false }))
    expect(await useOperator.getState().setAgent('wf', 'opencode', 'a/b', 2.5)).toBe(true)
    expect(api.setOperatorAgent).toHaveBeenCalledWith('wf', 'opencode', 'a/b', 2.5)
    expect(useOperator.getState().status?.agent).toBe('opencode')
  })

  it('setAgent keeps the error when the Operator is running', async () => {
    vi.mocked(api.setOperatorAgent).mockRejectedValue(new Error('stop the Operator first'))
    expect(await useOperator.getState().setAgent('wf', 'opencode', '', null)).toBe(false)
    expect(useOperator.getState().error).toBe('stop the Operator first')
  })

  it('acknowledge posts the ack and reloads status', async () => {
    vi.mocked(api.acknowledge).mockResolvedValue({ acked: 1 })
    vi.mocked(api.operator).mockResolvedValue(status({ open_escalations: 0 }))
    useOperator.setState({ status: status({ open_escalations: 2 }) })
    await useOperator.getState().acknowledge('wf')
    expect(api.acknowledge).toHaveBeenCalledWith('wf')
    expect(useOperator.getState().status?.open_escalations).toBe(0)
  })

  it('acknowledge reloads the selected run once, so the acknowledgement shows', async () => {
    const reload = vi.fn().mockResolvedValue(undefined)
    useRun.setState({ reload })
    vi.mocked(api.operator).mockResolvedValue(status({ open_escalations: 0 }))
    useOperator.setState({ status: status({ open_escalations: 1 }) })
    await useOperator.getState().acknowledge('wf')
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it('acknowledge reloads the run even when the status did not show the escalation', async () => {
    const reload = vi.fn().mockResolvedValue(undefined)
    useRun.setState({ reload })
    await useOperator.getState().acknowledge('wf')
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it('a poll that sees open escalations drop reloads the selected run', async () => {
    const reload = vi.fn().mockResolvedValue(undefined)
    useRun.setState({ reload })
    useOperator.setState({ status: status({ open_escalations: 2 }) })
    vi.mocked(api.operator).mockResolvedValueOnce(status({ open_escalations: 2 }))
    await useOperator.getState().load('wf')
    expect(reload).not.toHaveBeenCalled()
    vi.mocked(api.operator).mockResolvedValueOnce(status({ open_escalations: 1 }))
    await useOperator.getState().load('wf')
    expect(reload).toHaveBeenCalledTimes(1)
    vi.mocked(api.operator).mockResolvedValueOnce(status({ open_escalations: 3 }))
    await useOperator.getState().load('wf')
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it('modeLimit names the OS user, whether the Operator is running or stopped', () => {
    const named = 'Runs as harness-operator: it cannot read your token files or the workflows directory. In edit it can still run code nodes, which run as you.'
    expect(modeLimit(status({ os_user: 'harness-operator' }))).toBe(named)
    expect(modeLimit(status({ runs_as: 'harness-operator' }))).toBe(named)
  })

  it('modeLimit points at the setup when there is no Operator OS user', () => {
    expect(modeLimit(status())).toBe(NO_OS_USER_NOTE)
    expect(modeLimit(null)).toBe(NO_OS_USER_NOTE)
    expect(modeLimit(status())).not.toMatch(/2a|as your OS user/)
  })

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

  it("a poll does not clear the error a refused Start left", async () => {
    vi.mocked(api.startOperator).mockRejectedValue(new Error('The Operator runs as its own OS user'))
    await useOperator.getState().start('wf')
    await useOperator.getState().load('wf')
    expect(useOperator.getState().error).toBe('The Operator runs as its own OS user')
  })

  it('the next action that succeeds clears the error a refused Start left', async () => {
    vi.mocked(api.startOperator).mockRejectedValueOnce(new Error('refused'))
    await useOperator.getState().start('wf')
    vi.mocked(api.setOperatorMode).mockResolvedValue(status({ mode: 'monitor' }))
    await useOperator.getState().setMode('wf', 'monitor')
    expect(useOperator.getState().error).toBeNull()
  })

  it('a poll that succeeds clears the error a failed poll left', async () => {
    vi.mocked(api.operator).mockRejectedValueOnce(new Error('backend down'))
    await useOperator.getState().load('wf')
    expect(useOperator.getState().error).toBe('backend down')
    await useOperator.getState().load('wf')
    expect(useOperator.getState().error).toBeNull()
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
