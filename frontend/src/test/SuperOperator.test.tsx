import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const phone = vi.hoisted(() => ({ phone: false }))
vi.mock('../components/phone/usePhone', () => ({ usePhone: () => phone }))
const term = vi.hoisted(() => ({
  write: vi.fn((_data: unknown, done?: () => void) => done?.()),
  resize: vi.fn(), onData: vi.fn(), open: vi.fn(), dispose: vi.fn(), loadAddon: vi.fn(),
  textarea: undefined as unknown as HTMLTextAreaElement, cols: 80, rows: 24,
}))
vi.mock('@xterm/xterm', () => ({ Terminal: function Terminal() { return term } }))
vi.mock('@xterm/addon-fit', () => ({ FitAddon: function FitAddon() { return { fit: vi.fn() } } }))
vi.mock('@xterm/xterm/css/xterm.css', () => ({}))

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { superStatus: vi.fn(), startSuper: vi.fn(), stopSuper: vi.fn(), superOperators: vi.fn(), startOperator: vi.fn(), stopOperator: vi.fn(), operator: vi.fn(), handedFiles: vi.fn(), superIncidents: vi.fn(), clearIncident: vi.fn(), superReviews: vi.fn(), setDogs: vi.fn() } }
})
vi.mock('../components/TerminalPane', () => ({
  default: ({ socketUrl, onLocked }: { socketUrl?: string; onLocked?: () => void }) => (
    <div data-testid="term">{socketUrl}<button type="button" onClick={onLocked}>lapse</button></div>
  ),
}))

import { api, ApiError } from '../api/client'
import FloatingWindow from '../components/FloatingWindow'
import SuperOperatorButton from '../components/SuperOperator'
import FilesButton from '../components/files/FilesButton'
import ShellWindows from '../components/shell/ShellWindow'
import { useHanded, type HandedFile } from '../store/handed'
import { useShell, type Handoff } from '../store/shell'
import type { Incident, Review, SuperOperatorRow, SuperStatus } from '../types'

const status = (over: Partial<SuperStatus> = {}): SuperStatus => ({
  state: 'stopped', pid: null, started_at: null, channel: false, session_id: null, unread: 0, ...over,
})
const incident = (over: Partial<Incident> = {}): Incident => ({
  id: 1, slug: 'chat', state: 'open', attempts: 2, failures: 5, opened: 1700000000, closed: null, closed_by: null,
  reason: null, run_id: null, notes: [], ...over,
})
const review = (over: Partial<Review> = {}): Review => ({
  id: 1, kind: 'proposal', ref: 4, slug: 'chat', state: 'approved', verdict: 'approve', reasons: [], flags: [],
  note: null, model: 'opus', cost: 0.02, created: 1700000000, decided: 1700000060, ...over,
})
const rows: SuperOperatorRow[] = [
  { slug: 'chat', name: 'Chat', state: 'stopped', agent: 'claude_code', mode: 'edit', pending_wakes: 2 },
  { slug: 'probe', name: 'Probe', state: 'idle', agent: 'claude_code', mode: 'monitor', pending_wakes: 0 },
]

class FakeSocket {
  static instances: FakeSocket[] = []
  static OPEN = 1
  OPEN = 1
  readyState = 1
  binaryType = ''
  onopen: (() => void) | null = null
  onmessage: ((m: { data: unknown }) => void) | null = null
  onclose: ((e: { code: number }) => void) | null = null
  send = vi.fn()
  close = vi.fn()
  url: string
  constructor(url: string) {
    this.url = url
    FakeSocket.instances.push(this)
  }
}
const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
const file = (id: string, title: string): HandedFile => ({ id, title, path: `/p/${id}.md`, kind: 'text', size: 3, handed_at: 1 })
const handoff = (slug: string, id: string, reason: string): Handoff => ({
  id, slug, command: 'sudo apt install ripgrep', reason, cwd: '/home/me', state: 'waiting', exit: null, created_at: 1, tail: null,
})
let files: Record<string, HandedFile[]>
let shell: Record<string, Handoff[]>
const sock = (slug: string) => FakeSocket.instances.filter((x) => x.url.endsWith(`/ws/workflows/${slug}`))
/** Files and commands each keep a socket on a workflow's bus: a message goes to every one, as the bus does. */
const emit = (slug: string, msg: object) => act(() => sock(slug).forEach((x) => x.onmessage?.({ data: JSON.stringify(msg) })))

beforeEach(() => {
  files = { super: [], wf: [] }
  shell = { super: [], wf: [] }
  FakeSocket.instances = []
  vi.stubGlobal('WebSocket', FakeSocket)
  useShell.setState({ unlock: null, handoffs: [], open: [], status: null })
  useHanded.setState({ files: [], open: [] })
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url === '/api/shell/state') return json({ on: true, local: true, unlocked: false, has_password: false })
    const m = /^\/api\/workflows\/(\w+)\/shell(?:\/(\w+))?$/.exec(url)
    if (m) return json(m[2] ? shell[m[1]].find((h) => h.id === m[2]) : shell[m[1]].map((h) => ({ ...h, command: null, reason: null, cwd: null })))
    return new Response('', { status: 404 })
  }))
  vi.mocked(api.handedFiles).mockReset().mockImplementation(async (slug: string) => files[slug] ?? [])
  vi.mocked(api.superStatus).mockReset().mockResolvedValue(status())
  vi.mocked(api.superOperators).mockReset().mockResolvedValue(rows)
  vi.mocked(api.superIncidents).mockReset().mockResolvedValue([])
  vi.mocked(api.clearIncident).mockReset().mockResolvedValue([])
  vi.mocked(api.superReviews).mockReset().mockResolvedValue([])
  vi.mocked(api.setDogs).mockReset().mockResolvedValue(status({ state: 'idle', dogs: true, dogs_blocked: null }))
  vi.mocked(api.startSuper).mockReset().mockResolvedValue(status({ state: 'starting', pid: 7 }))
  vi.mocked(api.stopSuper).mockReset().mockResolvedValue(status())
  vi.mocked(api.startOperator).mockReset().mockResolvedValue({} as never)
  vi.mocked(api.stopOperator).mockReset().mockResolvedValue({} as never)
  vi.mocked(api.operator).mockReset().mockResolvedValue({ state: 'idle' } as never)
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const open = async () => {
  render(<SuperOperatorButton />)
  await userEvent.click(await screen.findByRole('button', { name: /Super/ }))
  return screen.findByRole('dialog', { name: 'Super-operator' })
}

/** The Workflows section starts folded: the tests that read the table open it first. */
const expand = async (win: HTMLElement) => {
  await userEvent.click(within(win).getByRole('button', { name: /^Workflows/ }))
}
/** Incidents and Files are menus in the header: open one and get its panel. */
const menu = async (win: HTMLElement, name: 'Incidents' | 'Files' | 'Reviews') => {
  await userEvent.click(within(win).getByRole('button', { name: new RegExp(`^${name}`) }))
  return within(win).findByRole('region', { name })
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
    await expand(win)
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
    await expand(win)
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
    await expand(win)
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

  it('shows a file the super-operator handed', async () => {
    files.super = [file('f1', 'Quarterly notes')]
    const win = await open()
    expect(api.handedFiles).toHaveBeenCalledWith('super')
    await menu(win, 'Files')
    await userEvent.click(await within(win).findByRole('button', { name: /Quarterly notes/ }))
    expect(await screen.findByRole('dialog', { name: 'Quarterly notes' })).toBeInTheDocument()
  })

  it('a file handed while the window is open appears without reload', async () => {
    const win = await open()
    await waitFor(() => expect(sock('super')).toHaveLength(2))
    await menu(win, 'Files')
    expect(within(win).getByText('Nothing handed to you yet.')).toBeInTheDocument()
    emit('super', { type: 'file_handed', file: file('n', 'Fresh file') })
    expect(await within(win).findByRole('button', { name: /Fresh file/ })).toBeInTheDocument()
  })

  it('shows a waiting command with its reason', async () => {
    shell.super = [handoff('super', 'h1', 'Install ripgrep for the search node')]
    await open()
    const cmd = await screen.findByRole('dialog', { name: 'Command from the super-operator' })
    expect(await within(cmd).findByText('Install ripgrep for the search node')).toBeInTheDocument()
  })

  it('closing the window stops its sockets', async () => {
    await open()
    await waitFor(() => expect(sock('super').length).toBeGreaterThan(0))
    cleanup()
    for (const x of sock('super')) expect(x.close).toHaveBeenCalled()
  })

  it('does not mix with the open workflow: its files and commands stay its own', async () => {
    files.wf = [file('w1', 'Workflow file')]
    files.super = [file('s1', 'Super file')]
    shell.wf = [handoff('wf', 'hw', 'Workflow reason')]
    shell.super = [handoff('super', 'hs', 'Super reason')]
    render(<><FilesButton slug="wf" /><ShellWindows slug="wf" /><SuperOperatorButton /></>)
    await userEvent.click(await screen.findByRole('button', { name: /Super/ }))
    const win = await screen.findByRole('dialog', { name: 'Super-operator' })
    await menu(win, 'Files')
    await within(win).findByRole('button', { name: /Super file/ })
    expect(await screen.findByText('Workflow reason')).toBeInTheDocument()
    expect(await screen.findByText('Super reason')).toBeInTheDocument()
    // loading the Super lists left the workflow's alone
    expect(useShell.getState().handoffs.map((h) => h.id)).toEqual(['hw'])
    expect(useHanded.getState().files.map((f) => f.id)).toEqual(['w1'])
    // a file handed to super reaches only the Super window
    await waitFor(() => expect(sock('super')).toHaveLength(2))
    emit('super', { type: 'file_handed', file: file('s2', 'Second super file') })
    expect(await within(win).findByRole('button', { name: /Second super file/ })).toBeInTheDocument()
    expect(useHanded.getState().files.map((f) => f.id)).toEqual(['w1'])
    // and one handed to the workflow only the workflow's
    emit('wf', { type: 'file_handed', file: file('w2', 'Second workflow file') })
    await waitFor(() => expect(useHanded.getState().files.map((f) => f.id)).toEqual(['w2', 'w1']))
    expect(within(win).queryByRole('button', { name: /Second workflow file/ })).not.toBeInTheDocument()
  })

  it('says so when no workflow has failed', async () => {
    const win = await open()
    await menu(win, 'Incidents')
    expect(await within(win).findByText('No workflow has failed.')).toBeInTheDocument()
  })

  it('lists an open incident with its attempts and notes', async () => {
    vi.mocked(api.superIncidents).mockResolvedValue([
      incident({
        notes: [
          { id: 1, at: 1700000000, kind: 'run', text: 'n1: boom', run_id: 'r1' },
          { id: 2, at: 1700000100, kind: 'fix', text: 'raised the timeout', run_id: null },
        ],
      }),
      incident({ id: 2, slug: 'old', state: 'closed', closed: 1700000500, closed_by: 'owner' }),
    ])
    const win = await open()
    const section = await menu(win, 'Incidents')
    expect(within(section).getByText('chat')).toBeInTheDocument()
    expect(within(section).getByText('2 of 3 fix attempts · 5 failed runs')).toBeInTheDocument()
    expect(within(section).getByText('Run failed').closest('li')).toHaveTextContent(/Run failed n1: boom$/)
    expect(within(section).getByText('Fix').closest('li')).toHaveTextContent(/Fix raised the timeout$/)
    expect(within(section).queryByRole('button', { name: 'Clear' })).not.toBeInTheDocument()
    expect(within(section).getByText('Earlier')).toBeInTheDocument()
  })

  it('offers Clear only on a handed incident', async () => {
    vi.mocked(api.superIncidents).mockResolvedValue([
      incident({ id: 1, slug: 'open-one' }),
      incident({ id: 2, slug: 'handed-one', state: 'handed', reason: 'needs a key' }),
    ])
    const win = await open()
    const section = await menu(win, 'Incidents')
    const buttons = within(section).getAllByRole('button', { name: 'Clear' })
    expect(buttons).toHaveLength(1)
    expect(buttons[0].closest('.super-incident')).toHaveTextContent('handed-one')
  })

  it('an earlier incident keeps its reason and notes, without a button', async () => {
    vi.mocked(api.superIncidents).mockResolvedValue([
      incident({
        id: 2, slug: 'old', state: 'closed', closed: 1700000500, closed_by: 'owner', reason: 'needs a key',
        notes: [{ id: 9, at: 1700000100, kind: 'fix', text: 'rotated the key', run_id: null }],
      }),
    ])
    const win = await open()
    const section = await menu(win, 'Incidents')
    await userEvent.click(within(section).getByText('Earlier'))
    expect(within(section).getByText('rotated the key')).toBeInTheDocument()
    expect(within(section).getByText('Reason: needs a key')).toBeInTheDocument()
    expect(within(section).queryByRole('button', { name: 'Clear' })).not.toBeInTheDocument()
  })

  it('a message note says Message sent before its text', async () => {
    vi.mocked(api.superIncidents).mockResolvedValue([
      incident({
        state: 'handed',
        notes: [{ id: 4, at: 1700000300, kind: 'message', text: 'The super-operator messaged this workflow\'s Operator after the handover.', run_id: null }],
      }),
    ])
    const win = await open()
    const section = await menu(win, 'Incidents')
    expect(within(section).getByText('Message sent').closest('li')).toHaveTextContent(
      /Message sent The super-operator messaged this workflow's Operator after the handover\.$/)
  })

  it('marks a handed incident and shows its reason', async () => {
    vi.mocked(api.superIncidents).mockResolvedValue([
      incident({
        state: 'handed', reason: 'needs an API key',
        notes: [{ id: 3, at: 1700000200, kind: 'handed', text: 'needs an API key', run_id: null }],
      }),
    ])
    const win = await open()
    const section = await menu(win, 'Incidents')
    expect(within(section).getByText('Handed to you')).toBeInTheDocument()
    expect(within(section).queryByText(/fix attempts/)).not.toBeInTheDocument()
    expect(within(section).getByText('Reason: needs an API key')).toBeInTheDocument()
    expect(within(section).getByText('Handed over')).toBeInTheDocument()
  })

  it('Clear asks first and then calls the API', async () => {
    vi.mocked(api.superIncidents).mockResolvedValue([incident({ id: 7, state: 'handed' })])
    const confirm = vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true)
    vi.stubGlobal('confirm', confirm)
    const win = await open()
    await menu(win, 'Incidents')
    const button = await within(win).findByRole('button', { name: 'Clear' })
    await userEvent.click(button)
    expect(confirm).toHaveBeenCalledWith('Clear this incident? The super-operator will work on this workflow again.')
    expect(api.clearIncident).not.toHaveBeenCalled()
    await userEvent.click(button)
    expect(api.clearIncident).toHaveBeenCalledWith(7)
  })

  it('shows the handed count on the toolbar button', async () => {
    vi.mocked(api.superStatus).mockResolvedValue(status({ state: 'idle', handed: 2 }))
    render(<SuperOperatorButton />)
    const badge = await screen.findByTitle('Handed to you')
    expect(badge).toHaveTextContent('2')
  })

  it("shows a note's text as text", async () => {
    vi.mocked(api.superIncidents).mockResolvedValue([
      incident({ notes: [{ id: 1, at: 1700000000, kind: 'note', text: '<b>x</b>', run_id: null }] }),
    ])
    const win = await open()
    await menu(win, 'Incidents')
    expect(await within(win).findByText('<b>x</b>')).toBeInTheDocument()
    expect(win.querySelector('b')).toBeNull()
  })

  it('removes a cleared incident and says no workflow has failed', async () => {
    vi.mocked(api.superIncidents).mockResolvedValue([incident({ id: 7, state: 'handed' })])
    vi.stubGlobal('confirm', vi.fn().mockReturnValue(true))
    const win = await open()
    await menu(win, 'Incidents')
    await userEvent.click(await within(win).findByRole('button', { name: 'Clear' }))
    expect(await within(win).findByText('No workflow has failed.')).toBeInTheDocument()
    expect(within(win).queryByText('chat')).not.toBeInTheDocument()
  })

  it('shows a failed clear in the Incidents section and keeps the row', async () => {
    vi.mocked(api.superIncidents).mockResolvedValue([incident({ id: 7, state: 'handed' })])
    vi.mocked(api.clearIncident).mockRejectedValue(new Error('not live'))
    vi.stubGlobal('confirm', vi.fn().mockReturnValue(true))
    const win = await open()
    await menu(win, 'Incidents')
    await userEvent.click(await within(win).findByRole('button', { name: 'Clear' }))
    const section = within(win).getByRole('region', { name: 'Incidents' })
    expect(await within(section).findByRole('alert')).toHaveTextContent('not live')
    expect(within(section).getByText('chat')).toBeInTheDocument()
  })

  it('a failed incidents load leaves the Operators table and shows no window error', async () => {
    vi.mocked(api.superIncidents).mockRejectedValue(new Error('incidents down'))
    const win = await open()
    await expand(win)
    expect(await within(win).findByText('Chat')).toBeInTheDocument()
    await menu(win, 'Incidents')
    const alerts = await within(win).findAllByRole('alert')
    expect(alerts).toHaveLength(1)
    expect(win.querySelector('.super-incidents')).toContainElement(alerts[0])
    expect(alerts[0]).toHaveTextContent('incidents down')
  })

  it('a second click while a clear is in flight calls the API once', async () => {
    vi.mocked(api.superIncidents).mockResolvedValue([incident({ id: 7, state: 'handed' })])
    let release!: (v: Incident[]) => void
    vi.mocked(api.clearIncident).mockReturnValue(new Promise((r) => { release = r }))
    vi.stubGlobal('confirm', vi.fn().mockReturnValue(true))
    const win = await open()
    await menu(win, 'Incidents')
    const button = await within(win).findByRole('button', { name: 'Clear' })
    await userEvent.click(button)
    await userEvent.click(button)
    expect(api.clearIncident).toHaveBeenCalledTimes(1)
    expect(button).toBeDisabled()
    await act(async () => release([]))
  })
  it('the last header button reads Hide and hides the window', async () => {
    const win = await open()
    const head = win.querySelector('header')!
    const last = [...head.children].at(-1) as HTMLElement
    expect(last).toHaveTextContent('Hide')
    expect(last).toHaveAttribute('title', 'Hide the window; the super-operator keeps running')
    expect(within(win).queryByRole('button', { name: 'Close' })).not.toBeInTheDocument()
    await userEvent.click(last)
    expect(screen.queryByRole('dialog', { name: 'Super-operator' })).not.toBeInTheDocument()
  })

  it('Escape with no menu open still hides the window', async () => {
    const win = await open()
    await userEvent.click(within(win).getByRole('button', { name: 'Start' }))
    win.focus()
    await userEvent.keyboard('{Escape}')
    expect(screen.queryByRole('dialog', { name: 'Super-operator' })).not.toBeInTheDocument()
  })

  it('Incidents and Files are header buttons with counts', async () => {
    vi.mocked(api.superIncidents).mockResolvedValue([incident({ id: 1 }), incident({ id: 2, slug: 'b', state: 'handed' }), incident({ id: 3, state: 'closed' })])
    files.super = [file('f1', 'Notes')]
    const win = await open()
    const head = win.querySelector('header')!
    expect(await within(head as HTMLElement).findByRole('button', { name: 'Incidents (2)' })).toHaveAttribute('aria-haspopup', 'true')
    expect(await within(head as HTMLElement).findByRole('button', { name: 'Files (1)' })).toHaveAttribute('aria-expanded', 'false')
    const names = [...head.querySelectorAll('button')].map((b) => b.textContent)
    expect(names.slice(-6)).toEqual(['Start', 'Dogs out', 'Incidents (2)', 'Files (1)', 'Reviews', 'Hide'])
  })

  it('the Incidents menu shows the incidents and Clear still works from it', async () => {
    vi.mocked(api.superIncidents).mockResolvedValue([incident({ id: 7, state: 'handed' })])
    vi.stubGlobal('confirm', vi.fn().mockReturnValue(true))
    const win = await open()
    const button = await within(win).findByRole('button', { name: 'Incidents (1)' })
    expect(within(win).queryByRole('region', { name: 'Incidents' })).not.toBeInTheDocument()
    await userEvent.click(button)
    expect(button).toHaveAttribute('aria-expanded', 'true')
    const panel = within(win).getByRole('region', { name: 'Incidents' })
    expect(win.querySelector('.super-body')).not.toContainElement(panel)
    await userEvent.click(within(panel).getByRole('button', { name: 'Clear' }))
    expect(api.clearIncident).toHaveBeenCalledWith(7)
  })

  it('a handed incident marks the Incidents button', async () => {
    vi.mocked(api.superIncidents).mockResolvedValue([incident({ id: 1 })])
    const win = await open()
    expect(await within(win).findByRole('button', { name: 'Incidents (1)' })).not.toHaveClass('super-menu-alert')
    vi.mocked(api.superIncidents).mockResolvedValue([incident({ id: 1 }), incident({ id: 2, state: 'handed' })])
    await userEvent.click(within(win).getByRole('button', { name: 'Start' }))
    expect(await within(win).findByRole('button', { name: 'Incidents (2)' })).toHaveClass('super-menu-alert')
  })

  it('opening Files closes Incidents, and a second click on the button closes it', async () => {
    const win = await open()
    await menu(win, 'Incidents')
    await menu(win, 'Files')
    expect(within(win).queryByRole('region', { name: 'Incidents' })).not.toBeInTheDocument()
    expect(within(win).getByRole('button', { name: 'Incidents' })).toHaveAttribute('aria-expanded', 'false')
    await userEvent.click(within(win).getByRole('button', { name: 'Files' }))
    expect(within(win).queryByRole('region', { name: 'Files' })).not.toBeInTheDocument()
  })

  it('Escape closes an open menu and leaves the window open', async () => {
    const win = await open()
    await menu(win, 'Incidents')
    await userEvent.keyboard('{Escape}')
    expect(within(win).queryByRole('region', { name: 'Incidents' })).not.toBeInTheDocument()
    expect(screen.getByRole('dialog', { name: 'Super-operator' })).toBeInTheDocument()
    await userEvent.keyboard('{Escape}')
    expect(screen.queryByRole('dialog', { name: 'Super-operator' })).not.toBeInTheDocument()
  })

  it('a click outside closes the menu', async () => {
    const win = await open()
    const panel = await menu(win, 'Files')
    await userEvent.click(within(panel).getByText('Nothing handed to you yet.'))
    expect(within(win).getByRole('region', { name: 'Files' })).toBeInTheDocument()
    await userEvent.click(within(win).getByText(/Runs as your own user/))
    expect(within(win).queryByRole('region', { name: 'Files' })).not.toBeInTheDocument()
  })

  it('opening a file closes the Files menu', async () => {
    files.super = [file('f1', 'Quarterly notes')]
    const win = await open()
    await menu(win, 'Files')
    await userEvent.click(await within(win).findByRole('button', { name: /Quarterly notes/ }))
    expect(await screen.findByRole('dialog', { name: 'Quarterly notes' })).toBeInTheDocument()
    expect(within(win).queryByRole('region', { name: 'Files' })).not.toBeInTheDocument()
  })

  it('workflows start collapsed: the table is not in the document', async () => {
    const win = await open()
    const heading = await within(win).findByRole('button', { name: /^Workflows \(2\)/ })
    expect(heading).toHaveAttribute('aria-expanded', 'false')
    expect(within(win).queryByRole('table')).not.toBeInTheDocument()
    expect(win.querySelector('.super-body')).not.toHaveClass('super-split')
  })

  it('expanding Workflows shows the table and gives the body the class super-split', async () => {
    const win = await open()
    await userEvent.click(await within(win).findByRole('button', { name: /^Workflows/ }))
    expect(within(win).getByRole('button', { name: /^Workflows/ })).toHaveAttribute('aria-expanded', 'true')
    expect(await within(win).findByRole('table', { name: 'Workflow Operators' })).toBeInTheDocument()
    expect(win.querySelector('.super-body')).toHaveClass('super-split')
    await userEvent.click(within(win).getByRole('button', { name: /^Workflows/ }))
    expect(within(win).queryByRole('table')).not.toBeInTheDocument()
  })

  it('the heading shows the count and what is waiting', async () => {
    vi.mocked(api.superOperators).mockResolvedValue([
      ...rows,
      { slug: 'c', name: 'C', state: 'idle', agent: 'claude_code', mode: 'edit', pending_wakes: 0 },
    ])
    const win = await open()
    expect(await within(win).findByRole('button', { name: 'Workflows (3) · 2 waiting' })).toBeInTheDocument()
  })

  it('the choice survives hiding and showing the window', async () => {
    const win = await open()
    await userEvent.click(await within(win).findByRole('button', { name: /^Workflows/ }))
    await userEvent.click(within(win).getByRole('button', { name: 'Hide' }))
    await userEvent.click(screen.getByRole('button', { name: /Super/ }))
    const again = await screen.findByRole('dialog', { name: 'Super-operator' })
    expect(within(again).getByRole('button', { name: /^Workflows/ })).toHaveAttribute('aria-expanded', 'true')
  })
  it('a pointer-down and move inside a file window does not drag the Super window', async () => {
    files.super = [file('f1', 'Quarterly notes')]
    const win = await open()
    const at = () => win.style.left + '/' + win.style.top
    const before = at()
    await menu(win, 'Files')
    await userEvent.click(await within(win).findByRole('button', { name: /Quarterly notes/ }))
    const fileWin = await screen.findByRole('dialog', { name: 'Quarterly notes' })
    fireEvent.pointerDown(fileWin, { clientX: 100, clientY: 100, pointerId: 1, button: 0 })
    fireEvent.pointerMove(fileWin, { clientX: 220, clientY: 180, pointerId: 1 })
    fireEvent.pointerUp(fileWin, { pointerId: 1 })
    expect(at()).toBe(before)
  })

  it('Escape inside a file window does not hide the Super window', async () => {
    files.super = [file('f1', 'Quarterly notes')]
    const win = await open()
    await menu(win, 'Files')
    await userEvent.click(await within(win).findByRole('button', { name: /Quarterly notes/ }))
    const fileWin = await screen.findByRole('dialog', { name: 'Quarterly notes' })
    fireEvent.keyDown(fileWin, { key: 'Escape' })
    expect(screen.getByRole('dialog', { name: 'Super-operator' })).toBeInTheDocument()
  })

  it('opens whole on screen when the viewport allows', async () => {
    const w = window.innerWidth, h = window.innerHeight
    window.innerWidth = 1200
    window.innerHeight = 800
    try {
      const win = await open()
      expect(parseFloat(win.style.left) + 1100).toBeLessThanOrEqual(1200)
      expect(parseFloat(win.style.top) + 780).toBeLessThanOrEqual(800)
    } finally {
      window.innerWidth = w
      window.innerHeight = h
    }
  })

  it('a pointer-down on a menu button or its panel does not drag', async () => {
    const win = await open()
    const before = win.style.left + '/' + win.style.top
    const z = win.style.zIndex
    const button = within(win).getByRole('button', { name: 'Incidents' })
    fireEvent.pointerDown(button, { clientX: 100, clientY: 100, pointerId: 1, button: 0 })
    fireEvent.pointerMove(button, { clientX: 300, clientY: 300, pointerId: 1 })
    expect(win.style.left + '/' + win.style.top).toBe(before)
    expect(Number(win.style.zIndex)).toBeGreaterThan(Number(z)) // raised, not dragged
    const panel = await menu(win, 'Incidents')
    fireEvent.pointerDown(panel, { clientX: 100, clientY: 100, pointerId: 1, button: 0 })
    fireEvent.pointerMove(panel, { clientX: 300, clientY: 300, pointerId: 1 })
    expect(win.style.left + '/' + win.style.top).toBe(before)
  })

  it('a pointer-down in a menu raises the window above another one', async () => {
    const win = await open()
    render(<FloatingWindow title="Other" onClose={() => {}}>x</FloatingWindow>)
    const other = screen.getByRole('dialog', { name: 'Other' })
    expect(Number(other.style.zIndex)).toBeGreaterThan(Number(win.style.zIndex))
    fireEvent.pointerDown(within(win).getByRole('button', { name: 'Files' }))
    expect(Number(win.style.zIndex)).toBeGreaterThan(Number(other.style.zIndex))
  })

  it('the heading shows no waiting count when nothing waits', async () => {
    vi.mocked(api.superOperators).mockResolvedValue([{ ...rows[1] }])
    const win = await open()
    expect(await within(win).findByRole('button', { name: 'Workflows (1)' })).toBeInTheDocument()
  })

  it('turning the switch on asks first and then calls the API', async () => {
    vi.mocked(api.superStatus).mockResolvedValue(status({ state: 'idle', dogs: false, dogs_blocked: null }))
    const confirm = vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true)
    vi.stubGlobal('confirm', confirm)
    const win = await open()
    const sw = await within(win).findByRole('switch', { name: 'Dogs out' })
    await waitFor(() => expect(sw).toBeEnabled())
    expect(sw).toHaveAttribute('aria-checked', 'false')
    expect(sw).toHaveAttribute('title', 'Let the reviewer decide approvals in edit workflows')
    await userEvent.click(sw)
    expect(confirm).toHaveBeenCalledWith(
      'Dogs out? Approval requests from edit workflows will be decided by the reviewer until you turn this off or the super-operator stops. Deploys, limit changes and anything over a budget still come to you.',
    )
    expect(api.setDogs).not.toHaveBeenCalled() // declined: nothing is called
    expect(sw).toHaveAttribute('aria-checked', 'false')
    await userEvent.click(sw)
    expect(api.setDogs).toHaveBeenCalledWith(true)
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
  })

  it('turning the switch off asks nothing', async () => {
    vi.mocked(api.superStatus).mockResolvedValue(status({ state: 'idle', dogs: true, dogs_blocked: null }))
    vi.mocked(api.setDogs).mockResolvedValue(status({ state: 'idle', dogs: false, dogs_blocked: null }))
    const confirm = vi.fn().mockReturnValue(true)
    vi.stubGlobal('confirm', confirm)
    const win = await open()
    const sw = await within(win).findByRole('switch', { name: 'Dogs out' })
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
    await userEvent.click(sw)
    expect(confirm).not.toHaveBeenCalled()
    expect(api.setDogs).toHaveBeenCalledWith(false)
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'))
  })

  it('a blocked switch is disabled and says why', async () => {
    vi.mocked(api.superStatus).mockResolvedValue(status({
      state: 'idle', dogs: false, dogs_blocked: 'The claude command was not found: the reviewer cannot run.', dogs_needs_start: false,
    }))
    const win = await open()
    const sw = await within(win).findByRole('switch', { name: 'Dogs out' })
    await waitFor(() => expect(sw).toBeDisabled())
    expect(sw).toHaveAttribute('title', 'The claude command was not found: the reviewer cannot run.')
    expect(within(win).getByText('The claude command was not found: the reviewer cannot run.')).toBeInTheDocument()
    await userEvent.click(sw)
    expect(api.setDogs).not.toHaveBeenCalled()
  })

  it('a switch that only needs a start is disabled with its reason in the title, and no note', async () => {
    vi.mocked(api.superStatus).mockResolvedValue(status({ dogs: false, dogs_blocked: 'Start the super-operator first.', dogs_needs_start: true }))
    const win = await open()
    const sw = await within(win).findByRole('switch', { name: 'Dogs out' })
    await waitFor(() => expect(sw).toBeDisabled())
    expect(sw).toHaveAttribute('title', 'Start the super-operator first.')
    expect(within(win).queryByText('Start the super-operator first.')).not.toBeInTheDocument()
  })

  it('a refused switch shows the error and keeps the state the server has', async () => {
    vi.mocked(api.superStatus).mockResolvedValue(status({ state: 'idle', dogs: false, dogs_blocked: null }))
    vi.mocked(api.setDogs).mockRejectedValue(new Error('Let the dogs out from this machine only.'))
    vi.stubGlobal('confirm', vi.fn().mockReturnValue(true))
    const win = await open()
    const sw = await within(win).findByRole('switch', { name: 'Dogs out' })
    await waitFor(() => expect(sw).toBeEnabled())
    await userEvent.click(sw)
    expect(await within(win).findByRole('alert')).toHaveTextContent('Let the dogs out from this machine only.')
    expect(sw).toHaveAttribute('aria-checked', 'false')
  })

  it('a second click while the switch is in flight sends one request', async () => {
    vi.mocked(api.superStatus).mockResolvedValue(status({ state: 'idle', dogs: false, dogs_blocked: null }))
    let answer!: (s: SuperStatus) => void
    vi.mocked(api.setDogs).mockReturnValue(new Promise<SuperStatus>((r) => (answer = r)))
    vi.stubGlobal('confirm', vi.fn().mockReturnValue(true))
    const win = await open()
    const sw = await within(win).findByRole('switch', { name: 'Dogs out' })
    await waitFor(() => expect(sw).toBeEnabled())
    await userEvent.click(sw)
    fireEvent.click(sw) // straight to the handler, past the disabled attribute's guard in userEvent
    await userEvent.click(sw)
    expect(api.setDogs).toHaveBeenCalledTimes(1)
    await act(async () => answer(status({ state: 'idle', dogs: true, dogs_blocked: null })))
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
  })

  it('a poll that says the dogs are in turns the switch off without a click', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      vi.mocked(api.superStatus).mockResolvedValue(status({ state: 'idle', dogs: true, dogs_blocked: null }))
      const win = await open()
      const sw = await within(win).findByRole('switch', { name: 'Dogs out' })
      await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
      vi.mocked(api.superStatus).mockResolvedValue(status({ state: 'idle', dogs: false, dogs_blocked: null }))
      await act(async () => {
        await vi.advanceTimersByTimeAsync(5_000)
      })
      await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'))
      expect(api.setDogs).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('a pointer-down on the switch does not drag the window', async () => {
    vi.mocked(api.superStatus).mockResolvedValue(status({ state: 'idle', dogs: false, dogs_blocked: null }))
    const win = await open()
    const sw = await within(win).findByRole('switch', { name: 'Dogs out' })
    const before = win.style.left + '/' + win.style.top
    fireEvent.pointerDown(sw, { clientX: 100, clientY: 100, pointerId: 1, button: 0 })
    fireEvent.pointerMove(sw, { clientX: 300, clientY: 300, pointerId: 1 })
    expect(win.style.left + '/' + win.style.top).toBe(before)
  })

  it('lists a decision with its verdict in words and its reasons on expanding', async () => {
    vi.mocked(api.superReviews).mockResolvedValue([
      review({ id: 2, kind: 'write', slug: 'feed', state: 'passed', verdict: 'pass', reasons: ['needs a look'], note: 'the reviewer was unsure' }),
      review({ id: 1, kind: 'proposal', slug: 'chat', state: 'approved', reasons: ['reads one file'] }),
    ])
    const win = await open()
    const panel = await menu(win, 'Reviews')
    const items = await within(panel).findAllByRole('group')
    expect(items).toHaveLength(2)
    expect(items[0]).toHaveTextContent('feed')
    expect(items[0]).toHaveTextContent('Write approval')
    expect(items[0]).toHaveTextContent('Passed to you')
    expect(items[1]).toHaveTextContent('Proposal')
    expect(items[1]).toHaveTextContent('Approved')
    const reason = within(items[0]).getByText('needs a look')
    expect(reason).not.toBeVisible()
    await userEvent.click(within(items[0]).getByText('Passed to you'))
    expect(reason).toBeVisible()
    expect(within(items[0]).getByText('the reviewer was unsure')).toBeVisible()
  })

  it('says so when nothing has been reviewed', async () => {
    const win = await open()
    const panel = await menu(win, 'Reviews')
    expect(await within(panel).findByText('Nothing has been reviewed yet.')).toBeInTheDocument()
  })

  it('names every state in words', async () => {
    const states: Review['state'][] = ['waiting', 'reviewing', 'approved', 'rejected', 'passed', 'returned', 'owner']
    vi.mocked(api.superReviews).mockResolvedValue(states.map((state, i) => review({ id: 10 - i, state, kind: 'test' })))
    const win = await open()
    const panel = await menu(win, 'Reviews')
    const items = await within(panel).findAllByRole('group')
    expect(items.map((i) => i.querySelector('.super-review-verdict')?.textContent)).toEqual([
      'Waiting', 'Reviewing', 'Approved', 'Rejected', 'Passed to you', 'Returned to you', 'You decided first',
    ])
    expect(items[0]).toHaveTextContent('Test')
  })

  it('shows reasons and flags as text', async () => {
    vi.mocked(api.superReviews).mockResolvedValue([
      review({
        state: 'rejected', reasons: ['<b>x</b>'], note: '<i>n</i>',
        flags: [{ id: 1, rule: 'shell', where: 'code', line: 3, text: '<img src=x onerror=alert(1)>' }],
      }),
    ])
    const win = await open()
    const panel = await menu(win, 'Reviews')
    await userEvent.click(await within(panel).findByText('Rejected'))
    expect(within(panel).getByText('<b>x</b>')).toBeInTheDocument()
    expect(within(panel).getByText('<i>n</i>')).toBeInTheDocument()
    expect(within(panel).getByText(/<img src=x onerror=alert\(1\)>/)).toBeInTheDocument()
    expect(within(panel).getByText(/shell/)).toBeInTheDocument()
    expect(panel.querySelector('b, i, img')).toBeNull()
  })

  it('counts the reviews still open on the Reviews button', async () => {
    vi.mocked(api.superReviews).mockResolvedValue([
      review({ id: 3, state: 'waiting', decided: null }),
      review({ id: 2, state: 'reviewing', decided: null }),
      review({ id: 1, state: 'approved' }),
    ])
    const win = await open()
    const button = await within(win).findByRole('button', { name: 'Reviews (2)' })
    expect(button).not.toHaveClass('super-menu-alert')
  })

  it('marks the Reviews button while a review passed to the owner in the last hour', async () => {
    const now = Date.now() / 1000
    vi.mocked(api.superReviews).mockResolvedValue([review({ state: 'passed', decided: now - 60 })])
    const win = await open()
    await waitFor(() => expect(within(win).getByRole('button', { name: /^Reviews/ })).toHaveClass('super-menu-alert'))
  })

  it('an old pass does not mark the Reviews button', async () => {
    const now = Date.now() / 1000
    vi.mocked(api.superReviews).mockResolvedValue([review({ state: 'returned', decided: now - 7200 })])
    const win = await open()
    await waitFor(() => expect(api.superReviews).toHaveBeenCalled())
    await within(win).findByRole('button', { name: 'Reviews' })
    expect(within(win).getByRole('button', { name: 'Reviews' })).not.toHaveClass('super-menu-alert')
  })
})

describe('the super-operator from a browser on another device', () => {
  const unlocks: string[] = []
  beforeEach(() => {
    unlocks.length = 0
    const base = globalThis.fetch
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/shell/state') return json({ on: true, local: false, unlocked: false, has_password: true })
      if (url === '/api/shell/unlock') {
        unlocks.push(String(init?.body))
        return json({ unlock: `tok${unlocks.length}` })
      }
      return base(url, init)
    }))
  })
  const typePassword = async (win: HTMLElement) => {
    await userEvent.type(await within(win).findByLabelText('Shell password'), 'secret-pw')
    await userEvent.click(within(win).getByRole('button', { name: 'Unlock' }))
  }

  it('asks for the shell password before Start, then starts and opens a terminal it can type in', async () => {
    const win = await open()
    await waitFor(() => expect(useShell.getState().status).not.toBeNull())
    await userEvent.click(within(win).getByRole('button', { name: 'Start' }))
    expect(api.startSuper).not.toHaveBeenCalled()
    await typePassword(win)
    await waitFor(() => expect(api.startSuper).toHaveBeenCalledTimes(1))
    expect(await within(win).findByTestId('term')).toHaveTextContent('/ws/super/terminal?type=1&unlock=tok1')
  })

  it('asks before opening the terminal of one already running, and again when the unlock lapses', async () => {
    vi.mocked(api.superStatus).mockResolvedValue(status({ state: 'idle' }))
    const win = await open()
    await typePassword(win)
    await userEvent.click(within(await within(win).findByTestId('term')).getByRole('button', { name: 'lapse' }))
    expect(within(win).queryByTestId('term')).not.toBeInTheDocument()
    expect(useShell.getState().unlock).toBeNull()
    await typePassword(win)
    expect(await within(win).findByTestId('term')).toHaveTextContent('unlock=tok2')
    expect(api.startSuper).not.toHaveBeenCalled()
  })

  it('lets the dogs out after the password, asking to confirm once', async () => {
    vi.mocked(api.superStatus).mockResolvedValue(status({ state: 'idle', dogs: false, dogs_blocked: null }))
    const ask = vi.spyOn(window, 'confirm').mockReturnValue(true)
    const win = await open()
    await within(win).findByLabelText('Shell password')
    await userEvent.click(within(win).getByRole('switch', { name: 'Dogs out' }))
    expect(api.setDogs).not.toHaveBeenCalled()
    await typePassword(win)
    await waitFor(() => expect(api.setDogs).toHaveBeenCalledWith(true))
    expect(ask).toHaveBeenCalledTimes(1)
    ask.mockRestore()
  })

  it('stops it without the password', async () => {
    vi.mocked(api.superStatus).mockResolvedValue(status({ state: 'idle' }))
    const win = await open()
    await within(win).findByLabelText('Shell password')
    await userEvent.click(within(win).getByRole('button', { name: 'Stop' }))
    expect(api.stopSuper).toHaveBeenCalled()
  })

  it('asks again and retries when the server says the unlock ended', async () => {
    useShell.setState({ unlock: 'old' })
    vi.mocked(api.startSuper).mockRejectedValueOnce(new ApiError(403, { error: 'shell_locked', message: 'Unlock first.' }))
    const win = await open()
    await waitFor(() => expect(useShell.getState().status).not.toBeNull())
    await userEvent.click(within(win).getByRole('button', { name: 'Start' }))
    await typePassword(win)
    await waitFor(() => expect(api.startSuper).toHaveBeenCalledTimes(2))
    expect(await within(win).findByTestId('term')).toHaveTextContent('unlock=tok1')
  })

  it('forgets a Start the owner did not unlock for once the window is hidden', async () => {
    const win = await open()
    await waitFor(() => expect(useShell.getState().status).not.toBeNull())
    await userEvent.click(within(win).getByRole('button', { name: 'Start' }))
    await within(win).findByLabelText('Shell password')
    await userEvent.click(within(win).getByRole('button', { name: 'Hide' }))
    act(() => useShell.getState().setUnlock('later'))
    expect(api.startSuper).not.toHaveBeenCalled()
  })
})
