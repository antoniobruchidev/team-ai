import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { github: vi.fn(), configureGitHub: vi.fn(), forgetGitHub: vi.fn() } }
})

import { ApiError, api } from '../api/client'
import GitHubDialog from '../components/GitHubDialog'
import type { GitHubStatus } from '../types'

const status = (patch: Partial<GitHubStatus> = {}): GitHubStatus => ({
  configured: false, repo: null, default_auth: 'subscription', error: null, exposed: false, ...patch,
})

beforeEach(() => {
  vi.mocked(api.github).mockReset().mockResolvedValue(status())
  vi.mocked(api.configureGitHub).mockReset()
  vi.mocked(api.forgetGitHub).mockReset().mockResolvedValue(undefined)
})
afterEach(cleanup)

describe('GitHubDialog', () => {
  it('shows the repo and that a token is set, never a token value', async () => {
    vi.mocked(api.github).mockResolvedValue(status({ configured: true, repo: 'o/r' }))
    render(<GitHubDialog onClose={() => {}} />)
    expect(await screen.findByText(/o\/r/)).toBeTruthy()
    expect(screen.getByText(/A token is set/)).toBeTruthy()
    const field = screen.getByLabelText('Token') as HTMLInputElement
    expect(field.type).toBe('password')
    expect(field.value).toBe('')
  })

  it('saves the token with the chosen default and clears the field', async () => {
    vi.mocked(api.configureGitHub).mockResolvedValue(status({ configured: true, repo: 'o/r', default_auth: 'api' }))
    render(<GitHubDialog onClose={() => {}} />)
    const field = (await screen.findByLabelText('Token')) as HTMLInputElement
    fireEvent.change(field, { target: { value: 'ghp_s3cret' } })
    fireEvent.click(screen.getByRole('radio', { name: 'API key' }))
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    })
    expect(api.configureGitHub).toHaveBeenCalledWith('ghp_s3cret', 'api')
    expect((screen.getByLabelText('Token') as HTMLInputElement).value).toBe('')
    expect(screen.queryByDisplayValue('ghp_s3cret')).toBeNull()
    expect((screen.getByRole('radio', { name: 'API key' }) as HTMLInputElement).checked).toBe(true)
  })

  it('changes only the default when the token field is empty', async () => {
    vi.mocked(api.github).mockResolvedValue(status({ configured: true, repo: 'o/r' }))
    vi.mocked(api.configureGitHub).mockResolvedValue(status({ configured: true, repo: 'o/r', default_auth: 'api' }))
    render(<GitHubDialog onClose={() => {}} />)
    await screen.findByText(/o\/r/)
    fireEvent.click(screen.getByRole('radio', { name: 'API key' }))
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    })
    expect(api.configureGitHub).toHaveBeenCalledWith(undefined, 'api')
  })

  it('shows the server message when GitHub refuses the token', async () => {
    vi.mocked(api.configureGitHub).mockRejectedValue(
      new ApiError(400, { error: 'github_rejected', message: 'Bad credentials' }),
    )
    render(<GitHubDialog onClose={() => {}} />)
    fireEvent.change(await screen.findByLabelText('Token'), { target: { value: 'nope' } })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    })
    expect(screen.getByText('Bad credentials')).toBeTruthy()
    expect((screen.getByLabelText('Token') as HTMLInputElement).value).toBe('')
  })

  it('forgets the token', async () => {
    vi.mocked(api.github).mockResolvedValue(status({ configured: true, repo: 'o/r' }))
    render(<GitHubDialog onClose={() => {}} />)
    await screen.findByText(/o\/r/)
    vi.mocked(api.github).mockResolvedValue(status())
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Forget' }))
    })
    expect(api.forgetGitHub).toHaveBeenCalled()
    expect(screen.queryByText(/A token is set/)).toBeNull()
  })

  it('explains instead of asking for a token while the operator runs as the owner', async () => {
    vi.mocked(api.github).mockResolvedValue(status({ exposed: true }))
    render(<GitHubDialog onClose={() => {}} />)
    expect(
      await screen.findByText('the operator must run as its own OS user: see scripts/setup-operator-user.sh'),
    ).toBeTruthy()
    expect(screen.queryByLabelText('Token')).toBeNull()
  })
})
