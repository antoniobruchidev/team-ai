import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { tickets: vi.fn(), ticket: vi.fn(), refreshTickets: vi.fn(), editTicket: vi.fn(), returnTicket: vi.fn(), dismissTicket: vi.fn(), github: vi.fn(), configureGitHub: vi.fn(), forgetGitHub: vi.fn(), outgoingTicket: vi.fn(), sendTicket: vi.fn() } }
})

import { ApiError, api } from '../api/client'
import TicketsBadge from '../components/Tickets'
import { useTickets } from '../store/tickets'
import { useWindows } from '../store/windows'
import type { Ticket, TicketRow } from '../types'

const row = (id: number, status: string, title = `T${id}`): TicketRow => ({
  id, file: `${id}.md`, title, kind: 'bug', status, workflow: 'wf', run_id: null,
  filed_by: 'op', filed_at: '2026-10-28T10:00:00Z', closed_by: null,
})
const rows = [row(3, 'closed'), row(2, 'open'), row(1, 'open'), { id: null, file: 'junk.md', unreadable: true, status: 'unreadable' } as TicketRow]

beforeEach(() => {
  vi.mocked(api.tickets).mockReset().mockResolvedValue(rows)
  vi.mocked(api.ticket).mockReset().mockResolvedValue({ ...row(2, 'open'), body: 'hello <script>window.__x=1</script>\n\n**bold**' })
  vi.mocked(api.refreshTickets).mockReset().mockResolvedValue([])
  vi.mocked(api.editTicket).mockReset()
  vi.mocked(api.returnTicket).mockReset()
  vi.mocked(api.dismissTicket).mockReset()
  vi.mocked(api.github).mockReset().mockResolvedValue({ configured: true, repo: 'o/r', default_auth: 'subscription', error: null, exposed: false })
  vi.mocked(api.outgoingTicket).mockReset()
  vi.mocked(api.sendTicket).mockReset()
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

  const rev = (n: number, author: 'operator' | 'owner', title: string, body: string) => ({
    n, author, at: `2026-10-28T1${n}:00:00Z`, title, body,
  })
  const full = (status: string, extra: Partial<Ticket> = {}): Ticket => ({
    ...row(2, status), body: 'second', revisions: [rev(1, 'operator', 'T2', 'first'), rev(2, 'owner', 'T2b', 'second')],
    returns: [], issue: null, pr: null, ...extra,
  })
  const openTicket = async (t: Ticket) => {
    vi.mocked(api.ticket).mockResolvedValue(t)
    useWindows.setState({ ticketsOpen: true })
    render(<TicketsBadge />)
    await userEvent.click(await screen.findByRole('button', { name: /#2 T2/ }))
    await screen.findByRole('heading', { name: /#2/ })
  }
  const buttons = () =>
    Array.from(screen.getByRole('dialog', { name: 'Tickets' }).querySelectorAll('button'))
      .map((b) => b.textContent ?? '')
      .filter((t) => !/^#\d/.test(t) && !/^Revision/.test(t))
      .sort()

  it('asks GitHub once on open, then loads the list', async () => {
    useWindows.setState({ ticketsOpen: true })
    render(<TicketsBadge />)
    await screen.findByText('junk.md · unreadable')
    expect(api.refreshTickets).toHaveBeenCalledTimes(1)
    expect(vi.mocked(api.refreshTickets).mock.invocationCallOrder[0]).toBeLessThan(
      vi.mocked(api.tickets).mock.invocationCallOrder.at(-1) as number,
    )
  })

  it('still loads the list when the refresh fails', async () => {
    vi.mocked(api.refreshTickets).mockRejectedValue(new Error('no github'))
    useWindows.setState({ ticketsOpen: true })
    render(<TicketsBadge />)
    expect(await screen.findByText('junk.md · unreadable')).toBeInTheDocument()
  })

  it('offers the owner actions on an open ticket', async () => {
    await openTicket(full('open'))
    expect(buttons()).toEqual(['Back', 'Close', 'Dismiss', 'Edit', 'Send back', 'Send to Claude'])
  })

  it('shows the notes and only Dismiss on a returned ticket', async () => {
    await openTicket(full('returned', { returns: [{ after: 2, at: '2026-10-28T12:00:00Z', notes: 'needs a repro' }] }))
    expect(screen.getByText(/waiting for the operator/)).toBeInTheDocument()
    expect(screen.getByText('needs a repro')).toBeInTheDocument()
    expect(buttons()).toEqual(['Back', 'Close', 'Dismiss'])
  })

  it('links the issue of a sent ticket and flags a closed pull request', async () => {
    await openTicket(full('sent', { issue: 'https://github.com/o/r/issues/5', pr_closed_unmerged: true }))
    const link = screen.getByRole('link', { name: /issue/i })
    expect(link).toHaveAttribute('href', 'https://github.com/o/r/issues/5')
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
    expect(screen.getByText(/pull request was closed without merging/)).toBeInTheDocument()
    expect(buttons()).toEqual(['Back', 'Close', 'Dismiss'])
  })

  it('also links the pull request of a sent ticket whose pull request was closed', async () => {
    await openTicket(full('sent', { issue: 'https://github.com/o/r/issues/5', pr: 'https://github.com/o/r/pull/9', pr_closed_unmerged: true }))
    expect(screen.getByRole('link', { name: /pull request on github/i })).toHaveAttribute('href', 'https://github.com/o/r/pull/9')
  })

  describe('Send to Claude', () => {
    const out = (auth: string, revision: number, body = 'Body with **stars** and <b>tags</b>\n  indented') => ({
      title: 'T2b', body, labels: [`claude:${auth}`], revision,
    })
    const start = async () => {
      vi.mocked(api.outgoingTicket).mockImplementation(async (_id, auth) => out(auth, auth === 'api' ? 8 : 7))
      await openTicket(full('open'))
      await userEvent.click(screen.getByRole('button', { name: 'Send to Claude' }))
      return screen.findByRole('dialog', { name: 'Send to Claude' })
    }

    it('shows exactly what will be posted, as plain text, with the reminder', async () => {
      const dlg = await start()
      expect(api.outgoingTicket).toHaveBeenCalledWith(2, 'subscription')
      const pre = await within(dlg).findByText(/Body with/)
      expect(pre.tagName).toBe('PRE')
      expect(pre.textContent).toBe('Body with **stars** and <b>tags</b>\n  indented')
      expect(pre.querySelector('b')).toBeNull()
      expect(within(dlg).getByText('T2b')).toBeInTheDocument()
      expect(within(dlg).getByText('claude:subscription')).toBeInTheDocument()
      const reminder = within(dlg).getByText(
        (_, el) => el?.tagName === 'DIV' && el.textContent === 'main must be protected on GitHub: pull requests only, with your review.',
      )
      expect(reminder.querySelector('code')?.textContent).toBe('main')
      expect((within(dlg).getByRole('radio', { name: 'Subscription' }) as HTMLInputElement).checked).toBe(true)
    })

    it('refetches when the switch flips and sends the new revision with the chosen auth', async () => {
      vi.mocked(api.sendTicket).mockResolvedValue({ ...full('sent'), issue: 'https://github.com/o/r/issues/5' })
      const dlg = await start()
      await within(dlg).findByText(/Body with/)
      await userEvent.click(within(dlg).getByRole('radio', { name: 'API key' }))
      expect(await within(dlg).findByText('claude:api')).toBeInTheDocument()
      expect(api.outgoingTicket).toHaveBeenLastCalledWith(2, 'api')
      await userEvent.click(within(dlg).getByRole('button', { name: 'Send' }))
      await waitFor(() => expect(api.sendTicket).toHaveBeenCalledWith(2, 'api', 8))
      await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Send to Claude' })).toBeNull())
      expect(await screen.findByRole('link', { name: /issue/i })).toBeInTheDocument()
    })

    it('updates the open detail to sent, with the issue link, once the send succeeds', async () => {
      vi.mocked(api.sendTicket).mockResolvedValue({ ...full('sent'), issue: 'https://github.com/o/r/issues/5' })
      const dlg = await start()
      await within(dlg).findByText(/Body with/)
      await userEvent.click(within(dlg).getByRole('button', { name: 'Send' }))
      const link = await screen.findByRole('link', { name: 'Issue on GitHub' })
      expect(link).toHaveAttribute('href', 'https://github.com/o/r/issues/5')
      expect(screen.getByText(/· sent ·/)).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Send to Claude' })).toBeNull()
    })

    it('starts on the saved default', async () => {
      vi.mocked(api.github).mockResolvedValue({ configured: true, repo: 'o/r', default_auth: 'api', error: null, exposed: false })
      const dlg = await start()
      await within(dlg).findByText('claude:api')
      expect(api.outgoingTicket).toHaveBeenCalledWith(2, 'api')
    })

    it('explains when GitHub is not set up and opens the GitHub dialog instead of Send', async () => {
      vi.mocked(api.github).mockResolvedValue({ configured: false, repo: null, default_auth: 'subscription', error: null, exposed: false })
      const dlg = await start()
      expect(await within(dlg).findByText(/GitHub is not set up/)).toBeInTheDocument()
      expect(within(dlg).queryByRole('button', { name: 'Send' })).toBeNull()
      await userEvent.click(within(dlg).getByRole('button', { name: 'Set up GitHub' }))
      expect(await screen.findByRole('dialog', { name: 'GitHub' })).toBeInTheDocument()
    })

    it("shows GitHub's message on a 502 and leaves the dialog and ticket open", async () => {
      vi.mocked(api.sendTicket).mockRejectedValue(new ApiError(502, { error: 'github_failed', message: 'GitHub said 500' }))
      const dlg = await start()
      await within(dlg).findByText(/Body with/)
      await userEvent.click(within(dlg).getByRole('button', { name: 'Send' }))
      expect(await within(dlg).findByText('GitHub said 500')).toBeInTheDocument()
      expect(screen.getByRole('dialog', { name: 'Send to Claude' })).toBeInTheDocument()
      expect(api.sendTicket).toHaveBeenCalledTimes(1)
    })

    it('on a stale revision shows the message, refetches and does not resend', async () => {
      vi.mocked(api.sendTicket).mockRejectedValue(new ApiError(409, 'the ticket changed since you confirmed'))
      const dlg = await start()
      await within(dlg).findByText(/Body with/)
      vi.mocked(api.outgoingTicket).mockResolvedValue(out('subscription', 9, 'newer text'))
      await userEvent.click(within(dlg).getByRole('button', { name: 'Send' }))
      expect(await within(dlg).findByText('the ticket changed since you confirmed')).toBeInTheDocument()
      expect(await within(dlg).findByText('newer text')).toBeInTheDocument()
      expect(api.sendTicket).toHaveBeenCalledTimes(1)
      await userEvent.click(within(dlg).getByRole('button', { name: 'Send' }))
      expect(api.sendTicket).toHaveBeenLastCalledWith(2, 'subscription', 9)
    })

    it('shows why instead of Send while the operator runs as the owner', async () => {
      vi.mocked(api.github).mockResolvedValue({ configured: true, repo: 'o/r', default_auth: 'subscription', error: null, exposed: true })
      const dlg = await start()
      expect(
        await within(dlg).findByText('the operator must run as its own OS user: see scripts/setup-operator-user.sh'),
      ).toBeInTheDocument()
      expect(within(dlg).queryByRole('button', { name: 'Send' })).toBeNull()
      expect(api.outgoingTicket).not.toHaveBeenCalled()
    })

    it('shows the message and keeps Send disabled when the ticket is no longer open', async () => {
      vi.mocked(api.outgoingTicket).mockRejectedValue(new ApiError(409, 'ticket 2 is sent, not open'))
      await openTicket(full('open'))
      await userEvent.click(screen.getByRole('button', { name: 'Send to Claude' }))
      const dlg = await screen.findByRole('dialog', { name: 'Send to Claude' })
      expect(await within(dlg).findByText('ticket 2 is sent, not open')).toBeInTheDocument()
      expect(within(dlg).getByRole('button', { name: 'Send' })).toBeDisabled()
    })

    it('Cancel closes without sending', async () => {
      const dlg = await start()
      await userEvent.click(within(dlg).getByRole('button', { name: 'Cancel' }))
      expect(screen.queryByRole('dialog', { name: 'Send to Claude' })).toBeNull()
      expect(api.sendTicket).not.toHaveBeenCalled()
    })
  })

  it('does not link a URL outside github.com', async () => {
    await openTicket(full('sent', { issue: 'javascript:alert(1)', pr: 'https://evil.example/pr/1' }))
    expect(screen.queryByRole('link')).toBeNull()
  })

  it('links the pull request of a merged ticket', async () => {
    await openTicket(full('merged', { pr: 'https://github.com/o/r/pull/9' }))
    expect(screen.getByRole('link', { name: /pull request/i })).toHaveAttribute('href', 'https://github.com/o/r/pull/9')
    expect(screen.getByText(/merged: pull and restart to use it/)).toBeInTheDocument()
  })

  it('shows the dismissal reason or the closing commit of a closed ticket', async () => {
    await openTicket(full('closed', { dismissed: 'not a bug' }))
    expect(screen.getByText(/not a bug/)).toBeInTheDocument()
  })

  it('saves an edit and shows the new body', async () => {
    await openTicket(full('open'))
    vi.mocked(api.editTicket).mockResolvedValue(full('open', { body: 'rewritten **now**', title: 'T2c' }))
    await userEvent.click(screen.getByRole('button', { name: 'Edit' }))
    const body = screen.getByLabelText('Body')
    await userEvent.clear(body)
    await userEvent.type(body, 'rewritten')
    expect(screen.getByLabelText('Preview')).toHaveTextContent('rewritten')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(api.editTicket).toHaveBeenCalledWith(2, 'T2', 'rewritten')
    expect(await screen.findByText('now')).toBeInTheDocument()
    expect(screen.queryByLabelText('Body')).toBeNull()
  })

  it('shows the server message when an edit is refused', async () => {
    await openTicket(full('open'))
    vi.mocked(api.editTicket).mockRejectedValue(new Error('ticket is sending'))
    await userEvent.click(screen.getByRole('button', { name: 'Edit' }))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText(/ticket is sending/)).toBeInTheDocument()
    expect(screen.getByLabelText('Body')).toBeInTheDocument()
  })

  it('needs notes to send back, then shows the returned state', async () => {
    await openTicket(full('open'))
    await userEvent.click(screen.getByRole('button', { name: 'Send back' }))
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled()
    await userEvent.type(screen.getByLabelText('Notes'), 'please add a repro')
    vi.mocked(api.returnTicket).mockResolvedValue(
      full('returned', { returns: [{ after: 2, at: '2026-10-28T12:00:00Z', notes: 'please add a repro' }] }),
    )
    await userEvent.click(screen.getByRole('button', { name: 'Send' }))
    expect(api.returnTicket).toHaveBeenCalledWith(2, 'please add a repro')
    expect(await screen.findByText(/waiting for the operator/)).toBeInTheDocument()
    expect(screen.getByText('please add a repro')).toBeInTheDocument()
  })

  it('dismisses a sent ticket', async () => {
    await openTicket(full('sent', { issue: 'https://github.com/o/r/issues/5', pr_closed_unmerged: true }))
    await userEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    await userEvent.type(screen.getByLabelText('Reason'), 'pull request closed')
    vi.mocked(api.dismissTicket).mockResolvedValue(full('closed', { dismissed: 'pull request closed' }))
    await userEvent.click(screen.getByRole('button', { name: 'Confirm dismiss' }))
    expect(api.dismissTicket).toHaveBeenCalledWith(2, 'pull request closed')
    expect(await screen.findByText(/Dismissed: pull request closed/)).toBeInTheDocument()
  })

  it('dismisses with a reason', async () => {
    await openTicket(full('open'))
    await userEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    expect(screen.getByRole('button', { name: 'Confirm dismiss' })).toBeDisabled()
    await userEvent.type(screen.getByLabelText('Reason'), 'duplicate')
    vi.mocked(api.dismissTicket).mockResolvedValue(full('closed', { dismissed: 'duplicate' }))
    await userEvent.click(screen.getByRole('button', { name: 'Confirm dismiss' }))
    expect(api.dismissTicket).toHaveBeenCalledWith(2, 'duplicate')
    expect(await screen.findByText(/Dismissed: duplicate/)).toBeInTheDocument()
  })

  it('lists revisions, shows a picked one and its changes against the previous', async () => {
    await openTicket(full('open'))
    await userEvent.click(screen.getByRole('button', { name: /Revision 1/ }))
    expect(screen.getByLabelText('Revision text')).toHaveTextContent('first')
    expect(screen.queryByRole('table', { name: 'Changes' })).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: /Revision 2/ }))
    await userEvent.click(screen.getByRole('button', { name: 'changes' }))
    const diff = screen.getByRole('table', { name: 'Changes' })
    expect(diff).toHaveTextContent('first')
    expect(diff).toHaveTextContent('second')
  })
})
