import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { answerBudget: vi.fn() } }
})

import { ApiError, api } from '../api/client'
import BudgetPing from '../components/BudgetPing'
import { initialRunData, useRun } from '../store/run'
import type { RunRecord } from '../types'

beforeEach(() => {
  vi.clearAllMocks()
  useRun.setState({
    ...initialRunData(),
    run: { id: 'run-abc123' } as unknown as RunRecord,
    status: 'running',
    budgetPing: { id: 7, budget_usd: 20, spent: 20.14 },
  })
})
afterEach(cleanup)

describe('BudgetPing', () => {
  it('budget ping buttons answer', async () => {
    vi.mocked(api.answerBudget).mockResolvedValue({})
    render(<BudgetPing />)
    expect(screen.getByText('This run reached its budget of $20.00 (spent $20.14).')).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: 'Keep running' }))
    expect(api.answerBudget).toHaveBeenCalledWith('run-abc123', 7, true)
    await waitFor(() => expect(useRun.getState().budgetPing).toBeNull())

    useRun.setState({ budgetPing: { id: 8, budget_usd: 20, spent: 20.5 } })
    await userEvent.click(await screen.findByRole('button', { name: 'Stop run' }))
    expect(api.answerBudget).toHaveBeenLastCalledWith('run-abc123', 8, false)
  })

  it('budget ping 409 clears', async () => {
    vi.mocked(api.answerBudget).mockRejectedValue(new ApiError(409, 'this ping is no longer open'))
    render(<BudgetPing />)
    await userEvent.click(screen.getByRole('button', { name: 'Keep running' }))
    await waitFor(() => expect(useRun.getState().budgetPing).toBeNull())
    expect(screen.queryByRole('button', { name: 'Stop run' })).toBeNull()
  })

  it('renders nothing without a ping', () => {
    useRun.setState({ budgetPing: null })
    const { container } = render(<BudgetPing />)
    expect(container.firstChild).toBeNull()
  })
})
