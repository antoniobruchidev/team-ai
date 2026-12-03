import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { superStatus: vi.fn(), startSuper: vi.fn(), stopSuper: vi.fn(), superOperators: vi.fn(), startOperator: vi.fn(), stopOperator: vi.fn(), operator: vi.fn() } }
})
vi.mock('../components/TerminalPane', () => ({
  default: ({ socketUrl }: { socketUrl?: string }) => <div data-testid="term">{socketUrl}</div>,
}))

import { api } from '../api/client'
import SuperOperatorButton from '../components/SuperOperator'
import type { SuperOperatorRow, SuperStatus } from '../types'

const status = (over: Partial<SuperStatus> = {}): SuperStatus => ({
  state: 'stopped', pid: null, started_at: null, channel: false, session_id: null, unread: 0, ...over,
})
const rows: SuperOperatorRow[] = [
  { slug: 'chat', name: 'Chat', state: 'stopped', agent: 'claude_code', mode: 'edit', pending_wakes: 2 },
  { slug: 'probe', name: 'Probe', state: 'idle', agent: 'claude_code', mode: 'monitor', pending_wakes: 0 },
]

beforeEach(() => {
  vi.mocked(api.superStatus).mockReset().mockResolvedValue(status())
  vi.mocked(api.superOperators).mockReset().mockResolvedValue(rows)
  vi.mocked(api.startSuper).mockReset().mockResolvedValue(status({ state: 'starting', pid: 7 }))
  vi.mocked(api.stopSuper).mockReset().mockResolvedValue(status())
  vi.mocked(api.startOperator).mockReset().mockResolvedValue({} as never)
  vi.mocked(api.stopOperator).mockReset().mockResolvedValue({} as never)
  vi.mocked(api.operator).mockReset().mockResolvedValue({ state: 'idle' } as never)
})
afterEach(cleanup)

const open = async () => {
  render(<SuperOperatorButton />)
  await userEvent.click(await screen.findByRole('button', { name: /Super/ }))
  return screen.findByRole('dialog', { name: 'Super-operator' })
}

describe('SuperOperatorButton', () => {
  it('shows its state and the count of waiting messages on the button', async () => {
    vi.mocked(api.superStatus).mockResolvedValue(status({ state: 'idle', unread: 3 }))
    render(<SuperOperatorButton />)
    const button = await screen.findByRole('button', { name: /Super/ })
    await waitFor(() => expect(button).toHaveAttribute('title', 'Super-operator: idle'))
    expect(within(button).getByText('3')).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('lists every workflow Operator and offers Start only for one that is not running', async () => {
    const win = await open()
    const table = await within(win).findByRole('table', { name: 'Workflow Operators' })
    const chat = (await within(table).findByText('Chat')).closest('tr')!
    const probe = within(table).getByText('Probe').closest('tr')!
    expect(within(chat).getByText('not running')).toBeInTheDocument()
    expect(within(chat).getByText('2')).toBeInTheDocument()
    expect(within(probe).getByText('idle')).toBeInTheDocument()
    expect(within(probe).queryByRole('button', { name: /Start/ })).not.toBeInTheDocument()
    expect(within(chat).queryByRole('button', { name: /Stop/ })).not.toBeInTheDocument()
    await userEvent.click(within(chat).getByRole('button', { name: 'Start the Operator of Chat' }))
    expect(api.startOperator).toHaveBeenCalledWith('chat')
  })

  it('offers Stop only for an idle Operator, and stops it', async () => {
    vi.mocked(api.superOperators).mockResolvedValue([
      ...rows,
      { slug: 'busy', name: 'Busy', state: 'busy', agent: 'claude_code', mode: 'edit', pending_wakes: 0 },
      { slug: 'gone', name: 'Gone', state: 'disconnected', agent: 'claude_code', mode: 'edit', pending_wakes: 0 },
    ])
    const win = await open()
    await within(win).findByText('Probe')
    for (const name of ['Chat', 'Busy', 'Gone']) {
      expect(within(win).queryByRole('button', { name: `Stop the Operator of ${name}` })).not.toBeInTheDocument()
    }
    await userEvent.click(within(win).getByRole('button', { name: 'Stop the Operator of Probe' }))
    expect(api.operator).toHaveBeenCalledWith('probe')
    expect(api.stopOperator).toHaveBeenCalledWith('probe')
  })

  it('does not stop an Operator that started working since the list was read', async () => {
    vi.mocked(api.operator).mockResolvedValue({ state: 'busy' } as never)
    const win = await open()
    await userEvent.click(await within(win).findByRole('button', { name: 'Stop the Operator of Probe' }))
    expect(await within(win).findByRole('alert')).toHaveTextContent('Probe was not stopped: its Operator is working, not idle')
    expect(api.stopOperator).not.toHaveBeenCalled()
  })

  it('has no terminal until it is started, then shows its own socket', async () => {
    const win = await open()
    expect(within(win).queryByTestId('term')).not.toBeInTheDocument()
    expect(within(win).getByText(/Runs as your own user/)).toBeInTheDocument()
    await userEvent.click(within(win).getByRole('button', { name: 'Start' }))
    expect(api.startSuper).toHaveBeenCalled()
    expect(await within(win).findByTestId('term')).toHaveTextContent('/ws/super/terminal')
    await userEvent.click(within(win).getByRole('button', { name: 'Stop' }))
    expect(api.stopSuper).toHaveBeenCalled()
    await waitFor(() => expect(within(win).queryByTestId('term')).not.toBeInTheDocument())
  })

  it('shows why a start was refused', async () => {
    vi.mocked(api.startSuper).mockRejectedValue(new Error('claude was not found'))
    const win = await open()
    await userEvent.click(within(win).getByRole('button', { name: 'Start' }))
    expect(await within(win).findByRole('alert')).toHaveTextContent('claude was not found')
  })
})
