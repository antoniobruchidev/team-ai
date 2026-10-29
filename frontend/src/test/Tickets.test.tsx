import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { tickets: vi.fn(), ticket: vi.fn(), refreshTickets: vi.fn(), editTicket: vi.fn(), returnTicket: vi.fn(), dismissTicket: vi.fn(), github: vi.fn(), configureGitHub: vi.fn(), forgetGitHub: vi.fn(), outgoingTicket: vi.fn(), sendTicket: vi.fn(), ticketApproval: vi.fn(), approveTicket: vi.fn(), reopenDesign: vi.fn(), buildTicket: vi.fn(), routineStatus: vi.fn(), previewTicket: vi.fn(), previewStatus: vi.fn(), stopPreview: vi.fn() } }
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
  vi.mocked(api.ticketApproval).mockReset()
  vi.mocked(api.approveTicket).mockReset()
  vi.mocked(api.reopenDesign).mockReset()
  vi.mocked(api.buildTicket).mockReset()
  vi.mocked(api.previewTicket).mockReset()
  vi.mocked(api.previewStatus).mockReset()
  vi.mocked(api.stopPreview).mockReset()
  vi.mocked(api.routineStatus).mockReset().mockResolvedValue({ configured: false, routine_id: null })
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

  describe('plan tickets', () => {
    const plan = (status: string, extra: Partial<Ticket> = {}): Ticket =>
      full(status, { kind: 'plan', stage: 'design', branch: null, ...extra })

    it('shows Approve design on an open plan ticket and commits the confirmed revision', async () => {
      vi.mocked(api.ticketApproval).mockResolvedValue({ stage: 'design', branch: 'plan/x', path: 'docs/d.md', revision: 2 })
      await openTicket(plan('open'))
      expect(screen.getByTestId('tk-stage')).toHaveTextContent('Design')
      expect(buttons()).toEqual(['Approve design', 'Back', 'Close', 'Dismiss', 'Edit', 'Send back'])
      await userEvent.click(screen.getByRole('button', { name: 'Approve design' }))
      const dlg = await screen.findByRole('dialog', { name: 'Approve design' })
      expect(dlg).toHaveTextContent('Commits revision 2 to docs/d.md on plan/x (a -2 suffix is added if that branch already exists).')
      vi.mocked(api.approveTicket).mockResolvedValue(plan('approved', { branch: 'plan/x' }))
      await userEvent.click(within(dlg).getByRole('button', { name: 'Approve' }))
      expect(api.approveTicket).toHaveBeenCalledWith(2, 2)
      expect(await screen.findByTestId('tk-stage')).toHaveTextContent('Approved')
    })

    it('refuses to approve when the ticket changed since the owner opened it', async () => {
      vi.mocked(api.ticketApproval).mockResolvedValue({ stage: 'design', branch: 'plan/x', path: 'docs/d.md', revision: 3 })
      await openTicket(plan('open'))
      await userEvent.click(screen.getByRole('button', { name: 'Approve design' }))
      const dlg = await screen.findByRole('dialog', { name: 'Approve design' })
      expect(await within(dlg).findByText('This ticket changed since you opened it. Go back and reopen it.')).toBeInTheDocument()
      expect(within(dlg).getByRole('button', { name: 'Approve' })).toBeDisabled()
      expect(api.approveTicket).not.toHaveBeenCalled()
    })

    it('shows Approve plan and Reopen design at the plan stage', async () => {
      await openTicket(plan('open', { stage: 'plan', branch: 'plan/x' }))
      expect(buttons()).toEqual(['Approve plan', 'Back', 'Close', 'Dismiss', 'Edit', 'Reopen design', 'Send back'])
      expect(screen.getByTestId('tk-stage')).toHaveTextContent('Plan')
      expect(screen.getByTestId('tk-stage')).toHaveTextContent('plan/x')
      vi.mocked(api.reopenDesign).mockResolvedValue(plan('open'))
      await userEvent.click(screen.getByRole('button', { name: 'Reopen design' }))
      expect(api.reopenDesign).toHaveBeenCalledWith(2)
    })

    it('shows Start build on an approved plan and names the routine route when configured', async () => {
      vi.mocked(api.routineStatus).mockResolvedValue({ configured: true, routine_id: 'rt_1' })
      await openTicket(plan('approved', { stage: 'plan' }))
      expect(buttons()).toEqual(['Back', 'Close', 'Dismiss', 'Edit', 'Reopen design', 'Start build'])
      await userEvent.click(screen.getByRole('button', { name: 'Start build' }))
      const dlg = await screen.findByRole('dialog', { name: 'Start build' })
      expect(await within(dlg).findByText(/claude\.ai\/code routine/)).toBeInTheDocument()
      vi.mocked(api.buildTicket).mockResolvedValue(plan('launching', { stage: 'plan' }))
      await userEvent.click(within(dlg).getByRole('button', { name: 'Start' }))
      expect(api.buildTicket).toHaveBeenCalledWith(2, 'subscription', 'auto')
      expect(await screen.findByText('Working…')).toBeInTheDocument()
      expect(buttons()).toEqual(['Back', 'Close'])
    })

    it('names GitHub Actions when no routine is configured', async () => {
      await openTicket(plan('approved', { stage: 'plan' }))
      await userEvent.click(screen.getByRole('button', { name: 'Start build' }))
      const dlg = await screen.findByRole('dialog', { name: 'Start build' })
      expect(await within(dlg).findByText(/GitHub Actions/)).toBeInTheDocument()
      await userEvent.click(within(dlg).getByRole('radio', { name: 'API key' }))
      vi.mocked(api.buildTicket).mockRejectedValue(new ApiError(502, { error: 'launch_failed', message: 'no runner' }))
      await userEvent.click(within(dlg).getByRole('button', { name: 'Start' }))
      expect(api.buildTicket).toHaveBeenCalledWith(2, 'api', 'auto')
      expect(await within(dlg).findByText(/no runner/)).toBeInTheDocument()
    })

    describe('preview', () => {
      const PR = 'https://github.com/o/r/pull/3'
      const URL7441 = 'https://cs1-7441.app.github.dev'
      const LOGIN = 'https://cs1-7441.app.github.dev/login?token=abc_123-x'

      it('starts a preview from a plan ticket with a pull request', async () => {
        await openTicket(plan('building', { stage: 'plan', pr: PR }))
        vi.mocked(api.previewTicket).mockResolvedValue(plan('building', { stage: 'plan', pr: PR, preview_status: 'starting' }))
        await userEvent.click(screen.getByRole('button', { name: 'Preview' }))
        expect(api.previewTicket).toHaveBeenCalledWith(2)
        expect(await screen.findByText('Preview starting…')).toBeInTheDocument()
        expect(screen.queryByRole('button', { name: 'Preview' })).toBeNull()
      })

      it('has no Preview without a pull request', async () => {
        await openTicket(plan('building', { stage: 'plan' }))
        expect(screen.queryByRole('button', { name: 'Preview' })).toBeNull()
      })

      it('shows the existing preview instead of a second Preview button', async () => {
        vi.mocked(api.previewStatus).mockResolvedValue({ status: 'starting', url: null, login_url: null, commit: null, tests: null })
        await openTicket(plan('building', { stage: 'plan', pr: PR, preview_status: 'starting' }))
        expect(screen.getByText('Preview starting…')).toBeInTheDocument()
        expect(screen.queryByRole('button', { name: 'Preview' })).toBeNull()
      })

      it('polls every 5 s while starting and shows the ready preview', async () => {
        vi.useFakeTimers({ shouldAdvanceTime: true })
        try {
          vi.mocked(api.previewStatus).mockResolvedValueOnce({ status: 'starting', url: null, login_url: null, commit: null, tests: null })
          await openTicket(plan('building', { stage: 'plan', pr: PR, preview_status: 'starting' }))
          vi.mocked(api.previewStatus).mockClear().mockResolvedValue({ status: 'ready', url: URL7441, login_url: LOGIN, commit: 'abc1234', tests: 'backend ok, web ok' })
          await act(async () => {
            await vi.advanceTimersByTimeAsync(3000)
          })
          // real time also elapsed since the interval started, so pin the 5 s loosely: none at 3 s, one by 5 s
          expect(api.previewStatus).not.toHaveBeenCalled()
          await act(async () => {
            await vi.advanceTimersByTimeAsync(2000)
          })
          const link = await screen.findByRole('link', { name: 'Open preview' })
          expect(link).toHaveAttribute('href', LOGIN)
          expect(screen.getByText(/abc1234/)).toBeInTheDocument()
          expect(screen.getByText(/backend ok, web ok/)).toBeInTheDocument()
          expect(screen.getByRole('button', { name: 'Stop preview' })).toBeInTheDocument()
          expect(api.previewStatus).toHaveBeenCalledTimes(1)
          await act(async () => {
            await vi.advanceTimersByTimeAsync(20000)
          })
          expect(api.previewStatus).toHaveBeenCalledTimes(1)
        } finally {
          vi.useRealTimers()
        }
      })

      it('stops a ready preview', async () => {
        vi.mocked(api.previewStatus).mockResolvedValue({ status: 'ready', url: URL7441, login_url: LOGIN, commit: 'abc1234', tests: 'ok' })
        await openTicket(plan('building', { stage: 'plan', pr: PR, preview_status: 'ready', preview_url: URL7441 }))
        await screen.findByRole('link', { name: 'Open preview' })
        vi.mocked(api.stopPreview).mockResolvedValue(plan('building', { stage: 'plan', pr: PR, preview_status: 'stopped' }))
        await userEvent.click(screen.getByRole('button', { name: 'Stop preview' }))
        expect(api.stopPreview).toHaveBeenCalledWith(2)
        expect(await screen.findByText('Preview stopped')).toBeInTheDocument()
        expect(screen.queryByRole('link', { name: 'Open preview' })).toBeNull()
        expect(screen.getByRole('button', { name: 'Preview' })).toBeInTheDocument()
      })

      it('drops a poll reply that was in flight when Stop was pressed, and stops polling', async () => {
        vi.useFakeTimers({ shouldAdvanceTime: true })
        try {
          const starting = { status: 'starting' as const, url: null, login_url: null, commit: null, tests: null }
          vi.mocked(api.previewStatus).mockResolvedValueOnce(starting)
          await openTicket(plan('building', { stage: 'plan', pr: PR, preview_status: 'starting' }))
          let late: (v: typeof starting) => void = () => undefined
          vi.mocked(api.previewStatus).mockClear().mockReturnValue(new Promise((r) => (late = r)))
          await act(async () => {
            await vi.advanceTimersByTimeAsync(5000)
          })
          expect(api.previewStatus).toHaveBeenCalledTimes(1)
          vi.mocked(api.stopPreview).mockResolvedValue(plan('building', { stage: 'plan', pr: PR, preview_status: 'stopped' }))
          await userEvent.click(screen.getByRole('button', { name: 'Stop preview' }))
          expect(await screen.findByText('Preview stopped')).toBeInTheDocument()
          await act(async () => {
            late(starting)
            await vi.advanceTimersByTimeAsync(20000)
          })
          expect(screen.getByText('Preview stopped')).toBeInTheDocument()
          expect(screen.queryByText('Preview starting…')).toBeNull()
          expect(api.previewStatus).toHaveBeenCalledTimes(1)
        } finally {
          vi.useRealTimers()
        }
      })

      it('carries no stale login link across a restart when the status fetch fails', async () => {
        vi.mocked(api.previewStatus).mockResolvedValue({ status: 'ready', url: URL7441, login_url: LOGIN, commit: 'abc1234', tests: 'ok' })
        await openTicket(plan('building', { stage: 'plan', pr: PR, preview_status: 'ready', preview_url: URL7441 }))
        await screen.findByRole('link', { name: 'Open preview' })
        vi.mocked(api.stopPreview).mockResolvedValue(plan('building', { stage: 'plan', pr: PR, preview_status: 'stopped' }))
        await userEvent.click(screen.getByRole('button', { name: 'Stop preview' }))
        await screen.findByText('Preview stopped')
        vi.mocked(api.previewTicket).mockResolvedValue(plan('building', { stage: 'plan', pr: PR, preview_status: 'ready', preview_url: URL7441 }))
        vi.mocked(api.previewStatus).mockRejectedValue(new Error('down'))
        await userEvent.click(screen.getByRole('button', { name: 'Preview' }))
        const link = await screen.findByRole('link', { name: 'Open preview' })
        expect(link).toHaveAttribute('href', URL7441)
      })

      it('shows the error of a failed preview', async () => {
        vi.mocked(api.previewStatus).mockResolvedValue({ status: 'failed', url: null, login_url: null, commit: null, tests: 'codespace quota exceeded' })
        await openTicket(plan('building', { stage: 'plan', pr: PR, preview_status: 'failed' }))
        expect(await screen.findByText(/codespace quota exceeded/)).toBeInTheDocument()
        expect(screen.getByRole('button', { name: 'Preview' })).toBeInTheDocument()
      })

      it.each(['https://cs1-7442.app.github.dev', 'http://cs1-7441.app.github.dev', 'https://cs1-7441.app.github.dev.evil.example/', 'https://cs1-7441.app.github.dev/login?token=a b', 'https://x-7441.app.github.devlogin?token=a', 'https://cs1-7441.app.github.dev/x', 'https://cs1-7441.app.github.dev/login?token=a.b'])(
        'does not link %s',
        async (url) => {
          vi.mocked(api.previewStatus).mockResolvedValue({ status: 'ready', url, login_url: url, commit: 'abc1234', tests: 'ok' })
          await openTicket(plan('building', { stage: 'plan', pr: PR, preview_status: 'ready' }))
          await screen.findByText(/abc1234/)
          expect(screen.queryByRole('link', { name: 'Open preview' })).toBeNull()
        },
      )

      it('links the plain preview URL when there is no login link', async () => {
        vi.mocked(api.previewStatus).mockResolvedValue({ status: 'ready', url: URL7441 + '/', login_url: null, commit: 'abc1234', tests: 'ok' })
        await openTicket(plan('building', { stage: 'plan', pr: PR, preview_status: 'ready' }))
        expect(await screen.findByRole('link', { name: 'Open preview' })).toHaveAttribute('href', URL7441 + '/')
      })
    })

    it('offers Run on Automatic or Codespace in the build dialog and posts codespace', async () => {
      await openTicket(plan('approved', { stage: 'plan' }))
      await userEvent.click(screen.getByRole('button', { name: 'Start build' }))
      const dlg = await screen.findByRole('dialog', { name: 'Start build' })
      expect(within(dlg).getByRole('radio', { name: 'Automatic' })).toBeChecked()
      await userEvent.click(within(dlg).getByRole('radio', { name: 'Codespace' }))
      expect(within(dlg).getByText('Route: Codespace (draws on your subscription allowance and GitHub Codespaces hours)')).toBeInTheDocument()
      vi.mocked(api.buildTicket).mockResolvedValue(plan('launching', { stage: 'plan' }))
      await userEvent.click(within(dlg).getByRole('button', { name: 'Start' }))
      expect(api.buildTicket).toHaveBeenCalledWith(2, 'subscription', 'codespace')
    })

    it('shows the session and pull request links while building', async () => {
      await openTicket(plan('building', { stage: 'plan', session_url: 'https://claude.ai/code/s1', pr: 'https://github.com/o/r/pull/3' }))
      expect(screen.getByRole('link', { name: /session/i })).toHaveAttribute('href', 'https://claude.ai/code/s1')
      expect(screen.getByRole('link', { name: /pull request/i })).toHaveAttribute('href', 'https://github.com/o/r/pull/3')
      expect(buttons()).toEqual(['Back', 'Close', 'Dismiss', 'Preview', 'Start build'])
    })

    it('does not link a session outside github.com and claude.ai', async () => {
      await openTicket(plan('building', { stage: 'plan', session_url: 'https://evil.example/x' }))
      expect(screen.queryByRole('link')).toBeNull()
    })

    it('offers Start via Actions on launch unknown and asks for the auth', async () => {
      await openTicket(plan('launch_unknown', { stage: 'plan', launch_error: 'timed out' }))
      expect(screen.getByText(/timed out/)).toBeInTheDocument()
      expect(screen.getByText('The session may have started: check claude.ai/code before starting again.')).toBeInTheDocument()
      expect(buttons()).toEqual(['Back', 'Close', 'Dismiss', 'Start via Actions'])
      vi.mocked(api.routineStatus).mockResolvedValue({ configured: true, routine_id: 'rt_1' })
      vi.mocked(api.buildTicket).mockResolvedValue(plan('launching', { stage: 'plan' }))
      await userEvent.click(screen.getByRole('button', { name: 'Start via Actions' }))
      const dlg = await screen.findByRole('dialog', { name: 'Start build' })
      expect(within(dlg).getByText(/GitHub Actions/)).toBeInTheDocument()
      await userEvent.click(within(dlg).getByRole('radio', { name: 'API key' }))
      await userEvent.click(within(dlg).getByRole('button', { name: 'Start' }))
      expect(api.buildTicket).toHaveBeenCalledWith(2, 'api', 'actions')
    })

    it('keeps an auth picked before the GitHub status arrives', async () => {
      let resolve!: (g: Awaited<ReturnType<typeof api.github>>) => void
      await openTicket(plan('approved', { stage: 'plan' }))
      vi.mocked(api.github).mockReturnValue(new Promise((r) => (resolve = r)))
      await userEvent.click(screen.getByRole('button', { name: 'Start build' }))
      const dlg = await screen.findByRole('dialog', { name: 'Start build' })
      await userEvent.click(within(dlg).getByRole('radio', { name: 'API key' }))
      resolve({ configured: true, repo: 'o/r', default_auth: 'subscription', error: null, exposed: false })
      await waitFor(() => expect(api.github).toHaveBeenCalled())
      await new Promise((r) => setTimeout(r, 0))
      expect(within(dlg).getByRole('radio', { name: 'API key' })).toBeChecked()
    })

    it('refetches the selected ticket when its row status changes', async () => {
      vi.mocked(api.tickets).mockResolvedValue([{ ...row(2, 'committing'), kind: 'plan' }])
      await openTicket(plan('committing'))
      expect(screen.getByText('Working…')).toBeInTheDocument()
      vi.mocked(api.ticket).mockResolvedValue(plan('approved', { stage: 'plan' }))
      act(() => useTickets.setState({ rows: [{ ...row(2, 'approved'), kind: 'plan' }] }))
      expect(await screen.findByRole('button', { name: 'Start build' })).toBeInTheDocument()
    })

    it('refreshes the rows when a build is refused', async () => {
      await openTicket(plan('approved', { stage: 'plan' }))
      await userEvent.click(screen.getByRole('button', { name: 'Start build' }))
      const dlg = await screen.findByRole('dialog', { name: 'Start build' })
      await within(dlg).findByText(/GitHub Actions/)
      const before = vi.mocked(api.tickets).mock.calls.length
      vi.mocked(api.buildTicket).mockRejectedValue(new ApiError(502, { error: 'launch_unknown', message: 'timed out' }))
      await userEvent.click(within(dlg).getByRole('button', { name: 'Start' }))
      await within(dlg).findByText(/timed out/)
      await waitFor(() => expect(vi.mocked(api.tickets).mock.calls.length).toBeGreaterThan(before))
    })

    it('refreshes the rows when an approval is refused', async () => {
      vi.mocked(api.ticketApproval).mockResolvedValue({ stage: 'design', branch: 'plan/x', path: 'docs/d.md', revision: 2 })
      await openTicket(plan('open'))
      await userEvent.click(screen.getByRole('button', { name: 'Approve design' }))
      const dlg = await screen.findByRole('dialog', { name: 'Approve design' })
      await within(dlg).findByText(/Commits revision/)
      const before = vi.mocked(api.tickets).mock.calls.length
      vi.mocked(api.approveTicket).mockRejectedValue(new ApiError(409, 'stale'))
      await userEvent.click(within(dlg).getByRole('button', { name: 'Approve' }))
      await waitFor(() => expect(vi.mocked(api.tickets).mock.calls.length).toBeGreaterThan(before))
    })

    it('lists approved and launch-unknown plan tickets first', async () => {
      vi.mocked(api.tickets).mockResolvedValue([row(5, 'closed'), { ...row(4, 'approved'), kind: 'plan' }, row(3, 'open'), { ...row(2, 'launch_unknown'), kind: 'plan' }, row(1, 'building')])
      useWindows.setState({ ticketsOpen: true })
      render(<TicketsBadge />)
      await screen.findByRole('button', { name: /#4 T4/ })
      const titles = screen.getAllByRole('button').filter((b) => /^#\d/.test(b.textContent ?? '')).map((b) => b.textContent?.slice(0, 5))
      expect(titles).toEqual(['#4 T4', '#3 T3', '#2 T2', '#5 T5', '#1 T1'])
    })

    it('bug tickets keep Send to Claude and show no plan buttons', async () => {
      await openTicket(full('open'))
      expect(screen.queryByTestId('tk-stage')).toBeNull()
      expect(buttons()).toEqual(['Back', 'Close', 'Dismiss', 'Edit', 'Send back', 'Send to Claude'])
    })
  })
})
