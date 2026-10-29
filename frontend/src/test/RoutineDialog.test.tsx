import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { github: vi.fn(), routineStatus: vi.fn(), configureRoutine: vi.fn(), forgetRoutine: vi.fn() } }
})

import { api } from '../api/client'
import RoutineDialog from '../components/RoutineDialog'
import { EXPOSED } from '../components/GitHubDialog'

beforeEach(() => {
  vi.mocked(api.github).mockReset().mockResolvedValue({ configured: true, repo: 'o/r', default_auth: 'subscription', error: null, exposed: false })
  vi.mocked(api.routineStatus).mockReset().mockResolvedValue({ configured: false, routine_id: null })
  vi.mocked(api.configureRoutine).mockReset()
  vi.mocked(api.forgetRoutine).mockReset().mockResolvedValue(undefined)
})
afterEach(cleanup)

describe('RoutineDialog', () => {
  it('saves the id and token and never shows the token again', async () => {
    vi.mocked(api.configureRoutine).mockResolvedValue({ configured: true, routine_id: 'rt_9' })
    render(<RoutineDialog onClose={() => {}} />)
    fireEvent.change(await screen.findByLabelText('Routine id'), { target: { value: 'rt_9' } })
    const token = screen.getByLabelText('Token') as HTMLInputElement
    expect(token.type).toBe('password')
    fireEvent.change(token, { target: { value: 'sk-secret' } })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    })
    expect(api.configureRoutine).toHaveBeenCalledWith('rt_9', 'sk-secret')
    expect(screen.getByText(/rt_9/)).toBeTruthy()
    expect((screen.getByLabelText('Token') as HTMLInputElement).value).toBe('')
    expect(screen.queryByDisplayValue('sk-secret')).toBeNull()
  })

  it('shows the exposed message instead of the fields', async () => {
    vi.mocked(api.github).mockResolvedValue({ configured: true, repo: 'o/r', default_auth: 'subscription', error: null, exposed: true })
    render(<RoutineDialog onClose={() => {}} />)
    expect(await screen.findByText(EXPOSED)).toBeTruthy()
    expect(screen.queryByLabelText('Token')).toBeNull()
    expect(screen.queryByLabelText('Routine id')).toBeNull()
  })

  it('forgets the routine', async () => {
    vi.mocked(api.routineStatus).mockResolvedValue({ configured: true, routine_id: 'rt_1' })
    render(<RoutineDialog onClose={() => {}} />)
    await screen.findByText(/rt_1/)
    vi.mocked(api.routineStatus).mockResolvedValue({ configured: false, routine_id: null })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Forget' }))
    })
    expect(api.forgetRoutine).toHaveBeenCalled()
    expect(screen.queryByText(/rt_1/)).toBeNull()
  })
})
