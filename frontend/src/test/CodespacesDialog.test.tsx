import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: { github: vi.fn(), codespacesConfig: vi.fn(), saveCodespacesConfig: vi.fn(), forgetCodespacesToken: vi.fn() },
  }
})

import { api } from '../api/client'
import CodespacesDialog from '../components/CodespacesDialog'

beforeEach(() => {
  vi.mocked(api.github).mockReset().mockResolvedValue({ configured: true, repo: 'o/r', default_auth: 'subscription', error: null, exposed: false })
  vi.mocked(api.codespacesConfig).mockReset().mockResolvedValue({ claude_token: false, separate_github_token: false })
  vi.mocked(api.saveCodespacesConfig).mockReset()
  vi.mocked(api.forgetCodespacesToken).mockReset().mockResolvedValue(undefined)
})
afterEach(cleanup)

describe('CodespacesDialog', () => {
  it('shows the help line and whether the Claude token is set', async () => {
    render(<CodespacesDialog onClose={() => {}} />)
    expect(await screen.findByText(/Claude token: not set/)).toBeTruthy()
    expect(screen.getByText('Make the Claude token with claude setup-token, just for this route, so you can revoke it alone.')).toBeTruthy()
  })

  it('shows set when configured', async () => {
    vi.mocked(api.codespacesConfig).mockResolvedValue({ claude_token: true, separate_github_token: false })
    render(<CodespacesDialog onClose={() => {}} />)
    expect(await screen.findByText(/Claude token: set/)).toBeTruthy()
  })

  it('uses password fields and clears them before the save resolves', async () => {
    let resolve!: (v: { claude_token: boolean; separate_github_token: boolean }) => void
    vi.mocked(api.saveCodespacesConfig).mockReturnValue(new Promise((r) => (resolve = r)))
    render(<CodespacesDialog onClose={() => {}} />)
    const claude = (await screen.findByLabelText('Claude token')) as HTMLInputElement
    const gh = screen.getByLabelText('Codespaces token (optional)') as HTMLInputElement
    expect(claude.type).toBe('password')
    expect(gh.type).toBe('password')
    fireEvent.change(claude, { target: { value: 'sk-secret' } })
    fireEvent.change(gh, { target: { value: 'ghp-secret' } })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    })
    expect(api.saveCodespacesConfig).toHaveBeenCalledWith({ claude_token: 'sk-secret', github_token: 'ghp-secret' })
    expect(claude.value).toBe('')
    expect(gh.value).toBe('')
    await act(async () => resolve({ claude_token: true, separate_github_token: true }))
    expect(screen.getByText(/Claude token: set/)).toBeTruthy()
    expect(screen.queryByDisplayValue('sk-secret')).toBeNull()
  })

  it('sends only the field that was filled', async () => {
    vi.mocked(api.saveCodespacesConfig).mockResolvedValue({ claude_token: true, separate_github_token: false })
    render(<CodespacesDialog onClose={() => {}} />)
    fireEvent.change(await screen.findByLabelText('Claude token'), { target: { value: 'sk-1' } })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    })
    expect(api.saveCodespacesConfig).toHaveBeenCalledWith({ claude_token: 'sk-1' })
  })

  it('disables Save while both fields are empty', async () => {
    render(<CodespacesDialog onClose={() => {}} />)
    const save = (await screen.findByRole('button', { name: 'Save' })) as HTMLButtonElement
    expect(save.disabled).toBe(true)
    fireEvent.change(screen.getByLabelText('Codespaces token (optional)'), { target: { value: 'x' } })
    expect(save.disabled).toBe(false)
  })

  it('Forget calls the right route', async () => {
    vi.mocked(api.codespacesConfig).mockResolvedValue({ claude_token: true, separate_github_token: true })
    render(<CodespacesDialog onClose={() => {}} />)
    const forgetClaude = await screen.findByRole('button', { name: 'Forget Claude token' })
    vi.mocked(api.codespacesConfig).mockResolvedValue({ claude_token: false, separate_github_token: true })
    await act(async () => {
      fireEvent.click(forgetClaude)
    })
    expect(api.forgetCodespacesToken).toHaveBeenCalledWith('claude_token')
    expect(screen.getByText(/Claude token: not set/)).toBeTruthy()
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Forget Codespaces token' }))
    })
    expect(api.forgetCodespacesToken).toHaveBeenCalledWith('github_token')
  })
})
