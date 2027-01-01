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
import { CodespacesPanel } from '../components/CodespacesDialog'

beforeEach(() => {
  vi.mocked(api.codespacesConfig).mockReset().mockResolvedValue({ separate_github_token: false })
  vi.mocked(api.saveCodespacesConfig).mockReset()
  vi.mocked(api.forgetCodespacesToken).mockReset().mockResolvedValue(undefined)
})
afterEach(cleanup)

const HELP = 'For the Codespace node and Preview. Leave it empty to use the token from the GitHub tab.'

describe('CodespacesDialog', () => {
  it('asks only for the GitHub token and says what it is for', async () => {
    render(<CodespacesPanel onClose={() => {}} />)
    expect(await screen.findByText(/Codespaces token: not set/)).toBeTruthy()
    expect(screen.getByText(HELP)).toBeTruthy()
    expect(screen.queryByText(/Claude/)).toBeNull()
    expect(screen.queryByLabelText('Claude token')).toBeNull()
  })

  it('shows set when configured', async () => {
    vi.mocked(api.codespacesConfig).mockResolvedValue({ separate_github_token: true })
    render(<CodespacesPanel onClose={() => {}} />)
    expect(await screen.findByText(/Codespaces token: set/)).toBeTruthy()
  })

  it('uses a password field and clears it before the save resolves', async () => {
    let resolve!: (v: { separate_github_token: boolean }) => void
    vi.mocked(api.saveCodespacesConfig).mockReturnValue(new Promise((r) => (resolve = r)))
    render(<CodespacesPanel onClose={() => {}} />)
    const gh = (await screen.findByLabelText('Codespaces token (optional)')) as HTMLInputElement
    expect(gh.type).toBe('password')
    fireEvent.change(gh, { target: { value: 'ghp-secret' } })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    })
    expect(api.saveCodespacesConfig).toHaveBeenCalledWith({ github_token: 'ghp-secret' })
    expect(gh.value).toBe('')
    await act(async () => resolve({ separate_github_token: true }))
    expect(screen.getByText(/Codespaces token: set/)).toBeTruthy()
    expect(screen.queryByDisplayValue('ghp-secret')).toBeNull()
  })

  it('disables Save while the field is empty', async () => {
    render(<CodespacesPanel onClose={() => {}} />)
    const save = (await screen.findByRole('button', { name: 'Save' })) as HTMLButtonElement
    expect(save.disabled).toBe(true)
    fireEvent.change(screen.getByLabelText('Codespaces token (optional)'), { target: { value: 'x' } })
    expect(save.disabled).toBe(false)
  })

  it('Forget calls the right route', async () => {
    vi.mocked(api.codespacesConfig).mockResolvedValue({ separate_github_token: true })
    render(<CodespacesPanel onClose={() => {}} />)
    const forget = await screen.findByRole('button', { name: 'Forget Codespaces token' })
    vi.mocked(api.codespacesConfig).mockResolvedValue({ separate_github_token: false })
    await act(async () => {
      fireEvent.click(forget)
    })
    expect(api.forgetCodespacesToken).toHaveBeenCalledWith('github_token')
    expect(screen.getByText(/Codespaces token: not set/)).toBeTruthy()
  })
})
