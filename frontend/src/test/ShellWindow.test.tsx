import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const phone = vi.hoisted(() => ({ phone: false }))
vi.mock('../components/phone/usePhone', () => ({ usePhone: () => phone }))

const term = vi.hoisted(() => ({
  write: vi.fn((_data: unknown, done?: () => void) => done?.()),
  resize: vi.fn(),
  onData: vi.fn(),
  open: vi.fn(),
  dispose: vi.fn(),
  loadAddon: vi.fn(),
  textarea: undefined as unknown as HTMLTextAreaElement,
  cols: 80,
  rows: 24,
}))
vi.mock('@xterm/xterm', () => ({
  Terminal: function Terminal() {
    return term
  },
}))
vi.mock('@xterm/addon-fit', () => ({
  FitAddon: function FitAddon() {
    return { fit: vi.fn() }
  },
}))
vi.mock('@xterm/xterm/css/xterm.css', () => ({}))

import ShellHost from '../components/shell/ShellWindow'
import { useShellAutoLock } from '../components/shell/ShellUnlock'
import { useDevice } from '../store/device'
import { useShell, type Handoff } from '../store/shell'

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

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

const COMMAND = 'sudo apt install ripgrep'
const full = (o: Partial<Handoff> = {}): Handoff => ({
  id: 'h1', slug: 'wf', command: COMMAND, reason: 'Install ripgrep for the search node', cwd: '/home/me/proj',
  state: 'waiting', exit: null, created_at: 100, tail: null, ...o,
})
/** What the bus and a locked device get. */
const bare = (o: Partial<Handoff> = {}): Handoff => ({ ...full(o), command: null, reason: null, cwd: null, tail: null })

let local: boolean
let list: Handoff[]
let handoff: Handoff
let unlockAnswer: { status: number; body: unknown }
let fetchMock: ReturnType<typeof vi.fn>
/** When set, the full GET of h1 waits for it (or answers with it). */
let getGate: Promise<Response> | null

const headerOf = (init?: RequestInit) => (init?.headers as Record<string, string> | undefined)?.['X-Shell-Unlock']

beforeEach(() => {
  phone.phone = false
  local = false
  list = []
  handoff = full()
  unlockAnswer = { status: 200, body: { unlock: 'tok-1' } }
  getGate = null
  FakeSocket.instances = []
  vi.stubGlobal('WebSocket', FakeSocket)
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  useShell.setState({ unlock: null, handoffs: [], open: [], status: null })
  useDevice.setState({ refusal: null })
  fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET'
    const allowed = local || headerOf(init) === 'tok-1'
    if (url === '/api/shell/state') return json({ on: true, local, unlocked: false, has_password: true })
    if (url === '/api/shell/unlock') return json(unlockAnswer.body, unlockAnswer.status)
    if (url === '/api/shell/lock') return json({ unlocked: false })
    if (url === '/api/workflows/wf/shell') return json(list.map((h) => (allowed ? h : { ...bare(h), locked: true })))
    if (url === '/api/workflows/wf/shell/h1') {
      if (method === 'DELETE') {
        if (!allowed) return json({ detail: { error: 'shell_locked' } }, 403)
        return json({ ...handoff, state: 'closed' })
      }
      if (getGate) return getGate
      return json(allowed ? handoff : { ...bare(handoff), locked: true })
    }
    return json({ detail: 'unexpected' }, 404)
  })
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  vi.useRealTimers()
})

const bus = () => FakeSocket.instances.find((s) => s.url.includes('/ws/workflows/wf'))!
const shellSockets = () => FakeSocket.instances.filter((s) => s.url.includes('/ws/shell/'))
const send = (h: Handoff) =>
  act(async () => {
    bus().onmessage?.({ data: JSON.stringify({ type: 'shell_handoff', handoff: h }) })
  })

async function mount() {
  render(<ShellHost slug="wf" />)
  await waitFor(() => expect(bus()).toBeTruthy())
  await waitFor(() => expect(useShell.getState().status).not.toBeNull())
}

describe('Shell windows', () => {
  it('a shell_handoff bus message opens a window titled Command from the Operator', async () => {
    local = true
    await mount()
    expect(screen.queryByRole('dialog')).toBeNull()
    await send(bare())
    expect(await screen.findByRole('dialog', { name: 'Command from the Operator' })).toBeTruthy()
  })

  it('a message for another workflow opens nothing', async () => {
    local = true
    await mount()
    await send(bare({ id: 'h9', slug: 'other' }))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('this machine fetches the full handoff, shows it as text and attaches the socket without asking', async () => {
    local = true
    await mount()
    await send(bare())
    const win = await screen.findByRole('dialog', { name: 'Command from the Operator' })
    const panel = await within(win).findByTestId('shell-command')
    expect(panel).toHaveTextContent(COMMAND)
    expect(win).toHaveTextContent('Install ripgrep for the search node')
    expect(win).toHaveTextContent('/home/me/proj')
    expect(win).toHaveTextContent(`${COMMAND.length} characters`)
    await waitFor(() => expect(shellSockets()).toHaveLength(1))
    expect(shellSockets()[0].url).toMatch(/\/ws\/shell\/h1$/)
    expect(within(win).queryByLabelText('Shell password')).toBeNull()
    expect(within(win).queryByText('Locked')).toBeNull()
  })

  it('no shell socket is opened until the full command has loaded', async () => {
    local = true
    let release!: (r: Response) => void
    getGate = new Promise((r) => { release = r })
    await mount()
    await send(bare())
    await screen.findByRole('dialog', { name: 'Command from the Operator' })
    await waitFor(() => expect(fetchMock.mock.calls.some((c) => c[0] === '/api/workflows/wf/shell/h1')).toBe(true))
    await act(async () => { await new Promise((r) => setTimeout(r, 20)) })
    expect(shellSockets()).toHaveLength(0)
    expect(screen.queryByTestId('shell-command')).toBeNull()
    await act(async () => release(json(handoff)))
    expect(await screen.findByTestId('shell-command')).toHaveTextContent(COMMAND)
    await waitFor(() => expect(shellSockets()).toHaveLength(1))
  })

  it('a failed GET shows a note and no terminal at all', async () => {
    local = true
    getGate = Promise.resolve(json({ detail: 'boom' }, 500))
    await mount()
    await send(bare())
    expect(await screen.findByRole('status')).toHaveTextContent('Could not load the command')
    await act(async () => { await new Promise((r) => setTimeout(r, 20)) })
    expect(shellSockets()).toHaveLength(0)
    expect(screen.queryByTestId('shell-command')).toBeNull()
  })

  it('dropping the unlock strips command, reason, cwd and tail from every handoff in the store', async () => {
    useShell.setState({ unlock: 'tok-1' })
    list = [full({ tail: 'done' }), full({ id: 'h2', state: 'exited', exit: 0, tail: 'out' })]
    await mount()
    await waitFor(() => expect(useShell.getState().handoffs.some((h) => h.command === COMMAND)).toBe(true))
    act(() => useShell.getState().setUnlock(null))
    for (const h of useShell.getState().handoffs) {
      expect(h).toMatchObject({ command: null, reason: null, cwd: null, tail: null })
    }
    expect(useShell.getState().handoffs.map((h) => h.state)).toEqual(['waiting', 'exited'])
  })

  it('a 3000-character command appears in full in the text panel', async () => {
    local = true
    const long = `echo ${'abcdefghij'.repeat(300)}`.slice(0, 3000)
    handoff = full({ command: long })
    await mount()
    await send(bare())
    const panel = await screen.findByTestId('shell-command')
    expect(panel.textContent).toContain(long)
    expect(screen.getByRole('dialog')).toHaveTextContent('3000 characters')
  })

  it('the command is shown as text, never as markup', async () => {
    local = true
    handoff = full({ command: 'echo "<img src=x onerror=alert(1)>"' })
    await mount()
    await send(bare())
    const panel = await screen.findByTestId('shell-command')
    expect(panel.querySelector('img')).toBeNull()
    expect(panel).toHaveTextContent('<img src=x onerror=alert(1)>')
  })

  it('a locked remote device shows Locked and the unlock prompt, never the command', async () => {
    await mount()
    await send(bare())
    const win = await screen.findByRole('dialog', { name: 'Command from the Operator' })
    expect(within(win).getByText('Locked')).toBeTruthy()
    expect(within(win).getByLabelText('Shell password')).toBeTruthy()
    expect(within(win).getByRole('button', { name: 'Unlock' })).toBeTruthy()
    expect(win).not.toHaveTextContent(COMMAND)
    expect(fetchMock.mock.calls.some((c) => c[0] === '/api/workflows/wf/shell/h1')).toBe(false)
    expect(shellSockets()).toHaveLength(0)
  })

  it.each([
    [403, 'shell_wrong', 'Wrong password.'],
    [423, 'shell_locked_out', 'Too many wrong passwords: clear it in Settings → Devices from this machine or another unlocked device.'],
    [429, 'shell_host_limit', 'Too many wrong passwords on this machine in the last hour.'],
    [409, 'shell_no_password', 'No shell password is set: run scripts/shell-password.sh on this machine.'],
  ])('a %s %s on unlock says: %s', async (status, error, text) => {
    unlockAnswer = { status, body: { detail: { error } } }
    await mount()
    await send(bare())
    await userEvent.type(await screen.findByLabelText('Shell password'), 'nope-nope')
    await userEvent.click(screen.getByRole('button', { name: 'Unlock' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(text)
    expect(useShell.getState().unlock).toBeNull()
    expect(shellSockets()).toHaveLength(0)
  })

  it('after the unlock the full handoff is fetched with the header and the socket opens with unlock=', async () => {
    await mount()
    await send(bare())
    await userEvent.type(await screen.findByLabelText('Shell password'), 'correct horse')
    await userEvent.click(screen.getByRole('button', { name: 'Unlock' }))
    const unlockCall = fetchMock.mock.calls.find((c) => c[0] === '/api/shell/unlock')!
    expect(JSON.parse(String(unlockCall[1]?.body))).toEqual({ password: 'correct horse' })
    expect(await screen.findByTestId('shell-command')).toHaveTextContent(COMMAND)
    const get = fetchMock.mock.calls.find((c) => c[0] === '/api/workflows/wf/shell/h1')!
    expect(headerOf(get[1])).toBe('tok-1')
    await waitFor(() => expect(shellSockets()).toHaveLength(1))
    expect(shellSockets()[0].url).toMatch(/\/ws\/shell\/h1\?unlock=tok-1$/)
    expect(useShell.getState().unlock).toBe('tok-1')
  })

  it('the unlock is never written to localStorage or sessionStorage', async () => {
    const setItem = vi.spyOn(Storage.prototype, 'setItem')
    await mount()
    await send(bare())
    await userEvent.type(await screen.findByLabelText('Shell password'), 'correct horse')
    await userEvent.click(screen.getByRole('button', { name: 'Unlock' }))
    await waitFor(() => expect(useShell.getState().unlock).toBe('tok-1'))
    expect(setItem.mock.calls.some((c) => String(c[1]).includes('tok-1'))).toBe(false)
  })

  it('Lock on an unlocked remote window ends the unlock here and on the server', async () => {
    useShell.setState({ unlock: 'tok-1' })
    await mount()
    await send(bare())
    await waitFor(() => expect(shellSockets()).toHaveLength(1))
    await userEvent.click(screen.getByRole('button', { name: 'Lock' }))
    expect(useShell.getState().unlock).toBeNull()
    expect(fetchMock.mock.calls.some((c) => c[0] === '/api/shell/lock' && c[1]?.method === 'POST' && c[1]?.headers?.['X-Shell-Unlock'] === 'tok-1')).toBe(true)
    expect(await screen.findByText('Locked')).toBeTruthy()
    expect(shellSockets()[0].close).toHaveBeenCalled()
  })

  it('this machine has no Lock button', async () => {
    local = true
    await mount()
    await send(bare())
    await screen.findByTestId('shell-command')
    expect(screen.queryByRole('button', { name: 'Lock' })).toBeNull()
  })

  it('a socket closed with 4423 drops the unlock and shows Locked without reconnecting', async () => {
    useShell.setState({ unlock: 'tok-1' })
    await mount()
    await send(bare())
    await waitFor(() => expect(shellSockets()).toHaveLength(1))
    await act(async () => shellSockets()[0].onclose?.({ code: 4423 }))
    expect(await screen.findByText('Locked')).toBeTruthy()
    expect(useShell.getState().unlock).toBeNull()
    expect(screen.queryByTestId('shell-command')).toBeNull()
    expect(shellSockets()).toHaveLength(1)
  })

  it('a shell socket closed with 4410 raises the waiting page and does not reconnect', async () => {
    local = true
    await mount()
    await send(bare())
    await waitFor(() => expect(shellSockets()).toHaveLength(1))
    await act(async () => shellSockets()[0].onclose?.({ code: 4410 }))
    expect(useDevice.getState().refusal).toBe('device_pending')
    expect(shellSockets()).toHaveLength(1)
  })

  it('hidden for 30 s: the unlock is dropped, POST /api/shell/lock is sent and the socket closes', async () => {
    useShell.setState({ unlock: 'tok-1' })
    function Both() {
      useShellAutoLock()
      return <ShellHost slug="wf" />
    }
    render(<Both />)
    await waitFor(() => expect(bus()).toBeTruthy())
    await waitFor(() => expect(useShell.getState().status).not.toBeNull())
    await send(bare())
    await waitFor(() => expect(shellSockets()).toHaveLength(1))
    vi.useFakeTimers()
    const hidden = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'))
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(29_000)
    })
    expect(useShell.getState().unlock).toBe('tok-1')
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000)
    })
    expect(useShell.getState().unlock).toBeNull()
    expect(fetchMock.mock.calls.some((c) => c[0] === '/api/shell/lock' && c[1]?.method === 'POST' && c[1]?.headers?.['X-Shell-Unlock'] === 'tok-1')).toBe(true)
    expect(shellSockets()[0].close).toHaveBeenCalled()
    hidden.mockRestore()
    vi.useRealTimers()
    expect(await screen.findByText('Locked')).toBeTruthy()
  })

  it('pagehide sends a request that outlives the page and ends this tab\'s unlock on the server', async () => {
    useShell.setState({ unlock: 'tok/1+' })
    const sent = vi.fn(async () => new Response('{}'))
    vi.stubGlobal('fetch', sent)
    function Probe() {
      useShellAutoLock()
      return null
    }
    render(<Probe />)
    window.dispatchEvent(new Event('pagehide'))
    expect(sent).toHaveBeenCalledWith('/api/shell/lock', { method: 'POST', keepalive: true, headers: { 'X-Shell-Unlock': 'tok/1+' } })
    sent.mockClear()
    useShell.setState({ unlock: null })
    window.dispatchEvent(new Event('pagehide'))
    expect(sent).not.toHaveBeenCalled()
  })

  it('back before 30 s keeps the unlock', async () => {
    useShell.setState({ unlock: 'tok-1' })
    function Probe() {
      useShellAutoLock()
      return null
    }
    render(<Probe />)
    vi.useFakeTimers()
    const vis = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    document.dispatchEvent(new Event('visibilitychange'))
    await vi.advanceTimersByTimeAsync(10_000)
    vis.mockReturnValue('visible')
    document.dispatchEvent(new Event('visibilitychange'))
    await vi.advanceTimersByTimeAsync(60_000)
    expect(useShell.getState().unlock).toBe('tok-1')
    expect(fetchMock.mock.calls.some((c) => c[0] === '/api/shell/lock')).toBe(false)
  })

  it.each([
    [{ state: 'exited', exit: 0 } as const, 'exit 0'],
    [{ state: 'cancelled' } as const, 'cancelled'],
    [{ state: 'closed' } as const, 'closed'],
    [{ state: 'expired' } as const, 'expired'],
  ])('once ended (%o) the window is read-only and shows %s', async (end, marker) => {
    local = true
    await mount()
    await send(bare())
    await waitFor(() => expect(shellSockets()).toHaveLength(1))
    const onData = term.onData.mock.calls.at(-1)![0] as (d: string) => void
    onData('\r')
    expect(shellSockets()[0].send).toHaveBeenCalledTimes(1)
    handoff = full(end)
    await send(bare(end))
    expect(await screen.findByText(marker, { selector: '.shell-end' })).toBeTruthy()
    shellSockets()[0].send.mockClear()
    onData('\r')
    expect(shellSockets()[0].send).not.toHaveBeenCalled()
  })

  it('closing a running window asks Stop the command?, then sends DELETE', async () => {
    local = true
    list = [full({ state: 'running' })]
    handoff = full({ state: 'running' })
    await mount()
    const win = await screen.findByRole('dialog', { name: 'Command from the Operator' })
    await userEvent.click(within(win).getByRole('button', { name: 'Close' }))
    expect(window.confirm).toHaveBeenCalledWith('Stop the command?')
    await waitFor(() =>
      expect(fetchMock.mock.calls.some((c) => c[0] === '/api/workflows/wf/shell/h1' && c[1]?.method === 'DELETE')).toBe(true),
    )
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('a No to Stop the command? keeps it running', async () => {
    local = true
    list = [full({ state: 'running' })]
    handoff = full({ state: 'running' })
    vi.mocked(window.confirm).mockReturnValue(false)
    await mount()
    const win = await screen.findByRole('dialog', { name: 'Command from the Operator' })
    await userEvent.click(within(win).getByRole('button', { name: 'Close' }))
    expect(fetchMock.mock.calls.some((c) => c[1]?.method === 'DELETE')).toBe(false)
    expect(screen.getByRole('dialog')).toBeTruthy()
  })

  it('closing an ended window only hides it', async () => {
    local = true
    await mount()
    await send(bare())
    await send(bare({ state: 'exited', exit: 3 }))
    await userEvent.click(await screen.findByRole('button', { name: 'Close' }))
    expect(window.confirm).not.toHaveBeenCalled()
    expect(fetchMock.mock.calls.some((c) => c[1]?.method === 'DELETE')).toBe(false)
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('a handoff still waiting when the canvas opens shows its window', async () => {
    local = true
    list = [full()]
    await mount()
    expect(await screen.findByRole('dialog', { name: 'Command from the Operator' })).toBeTruthy()
  })

  it('in the phone view no shell window opens; one line says to open TeamAI on a desktop', async () => {
    phone.phone = true
    local = true
    await mount()
    await send(bare())
    expect(await screen.findByText('A command from the Operator is waiting: open TeamAI on a desktop.')).toBeTruthy()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(shellSockets()).toHaveLength(0)
    await send(bare({ state: 'cancelled' }))
    expect(screen.queryByText(/A command from the Operator is waiting/)).toBeNull()
  })
})
