import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { secrets: vi.fn(), putSecret: vi.fn(), library: vi.fn() } }
})

import { api } from '../api/client'
import SecretFields from '../components/SecretFields'
import { useLibrary } from '../store/library'

const row = (name: string, version: number, secrets: string[], used_by: string[]) => ({
  name, version, type: `lib:${name}@${version}`, title: name, description: '', effect: 'read' as const,
  secrets: secrets.map((n) => ({ name: n, set: true })), packages: [], used_by, last_ran: null,
  proposal: null, proposed_by: 'owner', approved_at: 1,
})

beforeEach(() => {
  for (const f of Object.values(api)) vi.mocked(f).mockReset()
  vi.mocked(api.secrets).mockResolvedValue({ secrets: [{ name: 'TOKEN', set: true }], exposed: false })
  vi.mocked(api.putSecret).mockResolvedValue(undefined)
  vi.mocked(api.library).mockResolvedValue([
    row('a', 1, ['TOKEN'], ['w1', 'w2']), row('a', 2, ['TOKEN', 'KEY'], ['w3']), row('b', 1, ['OTHER'], ['w9']),
  ])
  useLibrary.setState(useLibrary.getInitialState(), true)
})
afterEach(cleanup)

describe('SecretFields', () => {
  it('shows a set secret as set with Replace, never a value, and an unset one as an input', async () => {
    render(<SecretFields names={['TOKEN', 'KEY']} />)
    expect(await screen.findByText('set')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Replace' })).toBeInTheDocument()
    const input = screen.getByLabelText('KEY') as HTMLInputElement
    expect(input.type).toBe('password')
    expect(input.autocomplete).toBe('off')
    expect(input.value).toBe('')
    expect(screen.queryByLabelText('TOKEN')).toBeNull()
  })

  it('counts the workflows using the secret across library versions', async () => {
    render(<SecretFields names={['TOKEN', 'KEY']} />)
    expect(await screen.findByText(/TOKEN.*used by 3 workflows/)).toBeInTheDocument()
    expect(screen.getByText(/KEY.*used by 1 workflow\b/)).toBeInTheDocument()
  })

  it('Save writes the value with PUT and clears the input', async () => {
    render(<SecretFields names={['KEY']} />)
    const input = (await screen.findByLabelText('KEY')) as HTMLInputElement
    await userEvent.type(input, 's3cret')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(api.putSecret).toHaveBeenCalledWith('KEY', 's3cret')
    await waitFor(() => expect(screen.queryByDisplayValue('s3cret')).toBeNull())
    expect(document.body.textContent).not.toContain('s3cret')
  })

  it('Replace opens an empty input; saving it goes back to set', async () => {
    render(<SecretFields names={['TOKEN']} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Replace' }))
    const input = screen.getByLabelText('TOKEN') as HTMLInputElement
    expect(input.value).toBe('')
    await userEvent.type(input, 'new')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(api.putSecret).toHaveBeenCalledWith('TOKEN', 'new')
    expect(await screen.findByRole('button', { name: 'Replace' })).toBeInTheDocument()
    expect(screen.queryByDisplayValue('new')).toBeNull()
  })

  it('keeps the typed value out of the error when the write fails', async () => {
    vi.mocked(api.putSecret).mockRejectedValue(new Error('secret names are upper-case'))
    render(<SecretFields names={['KEY']} />)
    await userEvent.type(await screen.findByLabelText('KEY'), 'v')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('secret names are upper-case')).toBeInTheDocument()
  })

  it('warns that the operator could read the secret from disk only when exposed', async () => {
    const { unmount } = render(<SecretFields names={['KEY']} />)
    await screen.findByLabelText('KEY')
    expect(screen.queryByText(/could read this from disk/)).toBeNull()
    unmount()
    vi.mocked(api.secrets).mockResolvedValue({ secrets: [], exposed: true })
    render(<SecretFields names={['KEY']} />)
    expect(await screen.findByText('The operator runs as you, so it could read this from disk')).toBeInTheDocument()
  })
})
