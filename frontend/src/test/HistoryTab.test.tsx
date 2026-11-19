import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { workflowLimits: vi.fn(), setWorkflowLimits: vi.fn(), runsPage: vi.fn() } }
})

import { ApiError, api } from '../api/client'
import HistoryTab from '../components/runpanel/HistoryTab'
import { useLimits } from '../store/limits'
import { initialRunData, useRun } from '../store/run'
import { useWorkflow } from '../store/workflow'
import type { RunSummary, Workflow } from '../types'

const attach = vi.fn()
const row = (id: string, over: Partial<RunSummary> = {}): RunSummary =>
  ({
    id, workflow_slug: 'wf', parent_run_id: null, status: 'completed', started_at: 1_700_000_000,
    finished_at: 1_700_000_000 + 45, goal_result: null, cost: 1.234, tokens_in: 0, tokens_out: 0,
    stop_reason: null, cost_pending: false, ...over,
  }) as RunSummary

beforeEach(() => {
  vi.clearAllMocks()
  useWorkflow.setState({ workflow: { slug: 'wf', revision: 1 } as unknown as Workflow })
  useRun.setState({ ...initialRunData(), attach })
  useLimits.setState({ slug: 'wf', limits: { budget_usd: null, ceiling_usd: null, paid_nodes: [] } })
  vi.mocked(api.workflowLimits).mockResolvedValue({ budget_usd: null, ceiling_usd: null, paid_nodes: [] })
})
afterEach(cleanup)

const cells = (id: string) => within(screen.getByTestId(`hist-${id}`))

describe('HistoryTab', () => {
  it('test runs carry a test chip', async () => {
    vi.mocked(api.runsPage).mockResolvedValue([row('tttttt1', { kind: 'test' }), row('rrrrrr2', { kind: 'run' })])
    render(<HistoryTab />)
    await screen.findByTestId('hist-tttttt1')
    expect(cells('tttttt1').getByText('test')).toBeTruthy()
    expect(cells('rrrrrr2').queryByText('test')).toBeNull()
  })

  it('history lists cost duration and result', async () => {
    vi.mocked(api.runsPage).mockResolvedValue([
      row('aaaaaa1', { finished_at: 1_700_000_000 + 3 * 3600 + 2 * 60 }),
      row('bbbbbb2'),
      row('cccccc3', { status: 'running', finished_at: null, cost: 0 }),
      row('dddddd4', { status: 'failed' }),
      row('eeeeee5', { status: 'interrupted' }),
    ])
    render(<HistoryTab />)
    await screen.findByTestId('hist-aaaaaa1')
    expect(cells('aaaaaa1').getByText('$1.23')).toBeTruthy()
    expect(cells('aaaaaa1').getByText('3h 02m')).toBeTruthy()
    expect(cells('aaaaaa1').getByText('completed')).toBeTruthy()
    expect(cells('bbbbbb2').getByText('45s')).toBeTruthy()
    expect(cells('cccccc3').getAllByText('running')).toHaveLength(2) // duration and result
    expect(cells('dddddd4').getByText('failed')).toBeTruthy()
    expect(cells('eeeeee5').getByText('interrupted')).toBeTruthy()
    expect(api.runsPage).toHaveBeenCalledWith('wf', undefined, undefined)
  })

  it('history shows stop reason text', async () => {
    vi.mocked(api.runsPage).mockResolvedValue([
      row('aaaaaa1', { status: 'stopped', stop_reason: 'ceiling of $20.00 reached' }),
      row('bbbbbb2', { status: 'stopped', stop_reason: 'stopped by you' }),
    ])
    render(<HistoryTab />)
    await screen.findByTestId('hist-aaaaaa1')
    expect(cells('aaaaaa1').getByText('ceiling of $20.00 reached')).toBeTruthy()
    expect(cells('bbbbbb2').getByText('stopped by you')).toBeTruthy()
  })

  it('history marks estimate', async () => {
    vi.mocked(api.runsPage).mockResolvedValue([row('aaaaaa1', { cost_pending: true }), row('bbbbbb2')])
    render(<HistoryTab />)
    await screen.findByTestId('hist-aaaaaa1')
    expect(cells('aaaaaa1').getByText('estimate')).toBeTruthy()
    expect(cells('bbbbbb2').queryByText('estimate')).toBeNull()
  })

  it('clicking a row attaches to that run', async () => {
    vi.mocked(api.runsPage).mockResolvedValue([row('aaaaaa1')])
    render(<HistoryTab />)
    await userEvent.click(await screen.findByTestId('hist-aaaaaa1'))
    expect(attach).toHaveBeenCalledWith('aaaaaa1')
  })

  it('load older pages', async () => {
    const first = Array.from({ length: 50 }, (_, i) => row(`run${String(i).padStart(4, '0')}`, { started_at: 2000 - i }))
    vi.mocked(api.runsPage).mockResolvedValueOnce(first).mockResolvedValueOnce([row('older1', { started_at: 5 })])
    render(<HistoryTab />)
    await userEvent.click(await screen.findByRole('button', { name: 'Load older' }))
    expect(api.runsPage).toHaveBeenLastCalledWith('wf', 1951, 'run0049') // the oldest started_at and id shown
    await screen.findByTestId('hist-older1')
    expect(screen.getByTestId('hist-run0000')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Load older' })).toBeNull() // a short page is the last
  })

  it('load older ignores clicks while a page is loading', async () => {
    const first = Array.from({ length: 50 }, (_, i) => row(`run${String(i).padStart(4, '0')}`, { started_at: 2000 - i }))
    let release!: (v: RunSummary[]) => void
    vi.mocked(api.runsPage)
      .mockResolvedValueOnce(first)
      .mockImplementationOnce(() => new Promise((r) => { release = r }))
    render(<HistoryTab />)
    const more = await screen.findByRole('button', { name: 'Load older' })
    await userEvent.click(more)
    await userEvent.click(more)
    expect(api.runsPage).toHaveBeenCalledTimes(2)
    release([row('older1', { started_at: 5 })])
    await screen.findByTestId('hist-older1')
  })

  it('switching workflow while a page loads shows only the new workflow', async () => {
    let release!: (v: RunSummary[]) => void
    vi.mocked(api.runsPage).mockImplementation((slug: string) =>
      slug === 'wf'
        ? new Promise<RunSummary[]>((r) => { release = r })
        : Promise.resolve([row('other1', { workflow_slug: 'other' })]),
    )
    render(<HistoryTab />)
    await waitFor(() => expect(api.runsPage).toHaveBeenCalledWith('wf', undefined, undefined))
    act(() => useWorkflow.setState({ workflow: { slug: 'other', revision: 1 } as unknown as Workflow }))
    await screen.findByTestId('hist-other1')
    await act(async () => release([row('wfrun1')]))
    expect(screen.queryByTestId('hist-wfrun1')).toBeNull()
    expect(screen.getByTestId('hist-other1')).toBeTruthy()
  })

  it('switching workflow drops the old rows and Load older', async () => {
    const first = Array.from({ length: 50 }, (_, i) => row(`run${String(i).padStart(4, '0')}`, { started_at: 2000 - i }))
    let release!: (v: RunSummary[]) => void
    vi.mocked(api.runsPage)
      .mockResolvedValueOnce(first)
      .mockImplementationOnce(() => new Promise((r) => { release = r }))
    render(<HistoryTab />)
    await screen.findByRole('button', { name: 'Load older' })
    act(() => useWorkflow.setState({ workflow: { slug: 'other', revision: 1 } as unknown as Workflow }))
    expect(screen.queryByTestId('hist-run0000')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Load older' })).toBeNull()
    await waitFor(() => expect(api.runsPage).toHaveBeenLastCalledWith('other', undefined, undefined))
    await act(async () => release([]))
    expect(await screen.findByText('No runs yet')).toBeTruthy()
  })

  it('limits save shows ceiling error', async () => {
    vi.mocked(api.runsPage).mockResolvedValue([])
    vi.mocked(api.setWorkflowLimits).mockRejectedValue(new ApiError(422, 'the ceiling must be higher than the budget'))
    render(<HistoryTab />)
    await userEvent.type(await screen.findByLabelText('Budget $'), '10')
    await userEvent.type(screen.getByLabelText('Ceiling $'), '5')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(api.setWorkflowLimits).toHaveBeenCalledWith('wf', 10, 5)
    expect((await screen.findByRole('alert')).textContent).toBe('the ceiling must be higher than the budget')
  })

  it('limits save stores the result and an empty field clears a limit', async () => {
    vi.mocked(api.runsPage).mockResolvedValue([])
    vi.mocked(api.workflowLimits).mockResolvedValue({ budget_usd: 8, ceiling_usd: 9, paid_nodes: ['n'] })
    vi.mocked(api.setWorkflowLimits).mockResolvedValue({ budget_usd: 8, ceiling_usd: null, paid_nodes: ['n'] })
    render(<HistoryTab />)
    const ceiling = (await screen.findByLabelText('Ceiling $')) as HTMLInputElement
    expect(ceiling.value).toBe('9')
    await userEvent.clear(ceiling)
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(api.setWorkflowLimits).toHaveBeenCalledWith('wf', 8, null)
    await waitFor(() => expect(useLimits.getState().limits?.ceiling_usd).toBeNull())
  })
})
