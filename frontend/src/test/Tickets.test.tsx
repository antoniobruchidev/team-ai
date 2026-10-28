import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { tickets: vi.fn(), ticket: vi.fn() } }
})

import { api } from '../api/client'
import TicketsBadge from '../components/Tickets'
import { useTickets } from '../store/tickets'
import { useWindows } from '../store/windows'
import type { TicketRow } from '../types'

const row = (id: number, status: string, title = `T${id}`): TicketRow => ({
  id, file: `${id}.md`, title, kind: 'bug', status, workflow: 'wf', run_id: null,
  filed_by: 'op', filed_at: '2026-10-28T10:00:00Z', closed_by: null,
})
const rows = [row(3, 'closed'), row(2, 'open'), row(1, 'open'), { id: null, file: 'junk.md', unreadable: true, status: 'unreadable' } as TicketRow]

beforeEach(() => {
  vi.mocked(api.tickets).mockReset().mockResolvedValue(rows)
  vi.mocked(api.ticket).mockReset().mockResolvedValue({ ...row(2, 'open'), body: 'hello <script>window.__x=1</script>\n\n**bold**' })
  useTickets.setState({ rows: [], error: null })
  useWindows.setState({ displays: [], ticketsOpen: false })
})
afterEach(() => {
  cleanup()
  document.getElementById('fw-layer')?.remove()
})

describe('Tickets', () => {
  it('counts open tickets on the badge', async () => {
    render(<TicketsBadge />)
    expect(await screen.findByRole('button', { name: 'Tickets 2' })).toBeInTheDocument()
  })

  it('lists open first and shows an unreadable file', async () => {
    useWindows.setState({ ticketsOpen: true })
    render(<TicketsBadge />)
    expect(await screen.findByText('junk.md · unreadable')).toBeInTheDocument()
    const titles = screen.getAllByRole('button').filter((b) => /^#\d/.test(b.textContent ?? '')).map((b) => b.textContent)
    expect(titles.map((t) => t?.slice(0, 5))).toEqual(['#2 T2', '#1 T1', '#3 T3'])
  })

  it('renders a ticket body through Markdown', async () => {
    useWindows.setState({ ticketsOpen: true })
    render(<TicketsBadge />)
    await userEvent.click(await screen.findByRole('button', { name: /#2 T2/ }))
    expect(await screen.findByText('bold')).toBeInTheDocument()
    expect(api.ticket).toHaveBeenCalledWith(2)
    expect(document.querySelector('script')).toBeNull()
  })

  it('has no controls that change a ticket', async () => {
    useWindows.setState({ ticketsOpen: true })
    render(<TicketsBadge />)
    await userEvent.click(await screen.findByRole('button', { name: /#2 T2/ }))
    await screen.findByText('bold')
    const dialog = screen.getByRole('dialog', { name: 'Tickets' })
    const names = Array.from(dialog.querySelectorAll('button'))
      .map((b) => b.textContent ?? '')
      .filter((t) => !/^#\d/.test(t))
    expect(names.sort()).toEqual(['Back', 'Close'])
  })

  it('goes back to the list', async () => {
    useWindows.setState({ ticketsOpen: true })
    render(<TicketsBadge />)
    await userEvent.click(await screen.findByRole('button', { name: /#2 T2/ }))
    await screen.findByText('bold')
    await userEvent.click(screen.getByRole('button', { name: 'Back' }))
    expect(screen.queryByRole('button', { name: 'Back' })).toBeNull()
    expect(screen.queryByText('bold')).toBeNull()
    expect(screen.getByRole('button', { name: /#1 T1/ })).toBeInTheDocument()
  })

  it('shows an error when the ticket cannot be fetched', async () => {
    vi.mocked(api.ticket).mockRejectedValue(new Error('gone'))
    useWindows.setState({ ticketsOpen: true })
    render(<TicketsBadge />)
    await userEvent.click(await screen.findByRole('button', { name: /#2 T2/ }))
    expect(await screen.findByText(/Could not load the ticket: gone/)).toBeInTheDocument()
  })

  it('shows a load error', async () => {
    vi.mocked(api.tickets).mockRejectedValue(new Error('down'))
    useWindows.setState({ ticketsOpen: true })
    render(<TicketsBadge />)
    await waitFor(() => expect(screen.getByText(/Could not load tickets: down/)).toBeInTheDocument())
  })
})
