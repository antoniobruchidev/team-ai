import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as client from '../api/client'
import { api } from '../api/client'
import TerminalPane from '../components/TerminalPane'
import PhoneView from '../components/phone/PhoneView'
import { usePhone } from '../components/phone/usePhone'
import { useOperator } from '../store/operator'
import { useSuperStatus } from '../store/superStatus'
import { initialRunData, useRun } from '../store/run'
import { useWindows } from '../store/windows'
import { useWorkflow } from '../store/workflow'
import type { OperatorStatus, SuperStatus, Workflow } from '../types'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, listStorage: vi.fn(), uploadStorage: vi.fn(), deleteStorageFile: vi.fn() }
})

const term = vi.hoisted(() => ({
  write: vi.fn((_data: unknown, done?: () => void) => done?.()),
  resize: vi.fn(),
  onData: vi.fn(),
  open: vi.fn(),
  dispose: vi.fn(),
  loadAddon: vi.fn(),
  parser: { registerOscHandler: vi.fn() },
  buffer: { active: { length: 0, baseY: 0, viewportY: 0, getLine: ((): unknown => undefined) as (i: number) => unknown } },
  textarea: undefined as unknown as HTMLTextAreaElement,
  cols: 40,
  rows: 3,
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

class FakeSocket {
  static instances: FakeSocket[] = []
  static OPEN = 1
  OPEN = 1
  readyState = 1
  binaryType = ''
  onmessage: ((m: { data: unknown }) => void) | null = null
  onclose: (() => void) | null = null
  send = vi.fn()
  close = vi.fn()
  url: string
  constructor(url: string) {
    this.url = url
    FakeSocket.instances.push(this)
  }
}

function mockWidth(matches: boolean) {
  vi.stubGlobal(
    'matchMedia',
    vi.fn((query: string) => ({
      matches,
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  )
}

/** The terminal sockets; the replies banner opens a workflow socket of its own. */
const termSockets = () => FakeSocket.instances.filter((s) => s.url.includes('/terminal'))

const start = vi.fn()
const stop = vi.fn()

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  FakeSocket.instances = []
  vi.stubGlobal('WebSocket', FakeSocket)
  term.textarea = document.createElement('textarea')
  term.buffer.active = { length: 0, baseY: 0, viewportY: 0, getLine: () => undefined }
  vi.spyOn(api, 'workflows').mockResolvedValue([])
  vi.spyOn(api, 'replies').mockResolvedValue([])
  vi.spyOn(api, 'superStatus').mockResolvedValue({ state: 'stopped', dogs: false, dogs_blocked: 'x' } as SuperStatus)
  useWorkflow.setState({ workflow: { slug: 'demo', name: 'Demo', nodes: [] } as unknown as Workflow })
  useOperator.setState({
    status: { mode: 'edit', state: 'idle' } as OperatorStatus,
    load: vi.fn(),
    startPolling: vi.fn(),
    stopPolling: vi.fn(),
    start,
    stop,
    error: null,
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('usePhone', () => {
  it('test_phone_width_shows_phone_view', () => {
    mockWidth(true)
    const { result } = renderHook(() => usePhone())
    expect(result.current.phone).toBe(true)
    expect(window.matchMedia).toHaveBeenCalledWith('(max-width: 640px)')
  })

  it('is not a phone on a wide screen', () => {
    mockWidth(false)
    expect(renderHook(() => usePhone()).result.current.phone).toBe(false)
  })

  it('ignores a canvas choice saved by an earlier version', () => {
    mockWidth(true)
    localStorage.setItem('harness.phoneView', 'canvas')
    expect(renderHook(() => usePhone()).result.current.phone).toBe(true)
    localStorage.removeItem('harness.phoneView')
  })
})

describe('PhoneView', () => {
  it('shows the picker and the footer slot with the lines and slug, and no Canvas switch', () => {
    const footer = vi.fn((lines: string[], slug: string) => <div>{`footer ${slug} ${lines.length}`}</div>)
    render(<PhoneView footer={footer} />)
    expect(screen.getByText('Demo')).toBeTruthy()
    expect(screen.getByText('footer demo 0')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Canvas' })).toBeNull()
  })

  it('the phone header shows the Dogs out badge while it is on', async () => {
    vi.mocked(api.superStatus).mockResolvedValue({ state: 'idle', dogs: true, dogs_blocked: null } as SuperStatus)
    render(<PhoneView />)
    await waitFor(() => expect(useSuperStatus.getState().status).not.toBeNull()) // the status has loaded
    const badge = screen.getByText('Dogs out')
    expect(badge.getAttribute('title')).toBe('The reviewer is deciding approvals in edit workflows')
    expect(badge.closest('.phone-top')).toBeTruthy()
  })

  it('the phone header has no badge while the dogs are in', async () => {
    vi.mocked(api.superStatus).mockResolvedValue({ state: 'idle', dogs: false, dogs_blocked: null } as SuperStatus)
    render(<PhoneView />)
    await waitFor(() => expect(useSuperStatus.getState().status?.dogs).toBe(false)) // the status has loaded
    expect(screen.queryByText('Dogs out')).toBeNull()
  })

  it('shows the attribution link on the phone', () => {
    render(<PhoneView />)
    const link = screen.getByRole('link', { name: 'Built on TeamAI by Antonio Bruchi' })
    expect(link.getAttribute('href')).toBe('https://antoniobruchi.dev')
  })

  it('test_readonly_pane_sends_no_input', () => {
    render(<PhoneView />)
    expect(term.onData).not.toHaveBeenCalled()
    expect(term.textarea.readOnly).toBe(true)
    expect(term.textarea.getAttribute('inputmode')).toBe('none')
  })

  it('the desktop pane still registers onData and sends keystrokes', () => {
    render(<TerminalPane slug="demo" popout={false} />)
    expect(term.onData).toHaveBeenCalledTimes(1)
    const handler = term.onData.mock.calls[0]![0] as (d: string) => void
    handler('x')
    expect(termSockets()[0]!.send).toHaveBeenCalledWith(new TextEncoder().encode('x'))
  })

  it('starts no screen timer after unmount', () => {
    vi.useFakeTimers()
    const { unmount } = render(<PhoneView />)
    const sock = termSockets()[0]!
    act(() => sock.onmessage?.({ data: new ArrayBuffer(0) }))
    expect(vi.getTimerCount()).toBeGreaterThan(0)
    unmount()
    const write = term.write.mock.calls.at(-1)![1] as () => void
    write() // a late write callback
    expect(vi.getTimerCount()).toBe(0)
  })

  it('shows the disconnected message and a Stop control', async () => {
    useOperator.setState({ status: { mode: 'edit', state: 'disconnected' } as OperatorStatus })
    render(<PhoneView />)
    expect(screen.getByText(/harness tools stopped answering/)).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: 'Stop operator' }))
    expect(stop).toHaveBeenCalledWith('demo')
  })

  it('shows Loading and no Start while the status is not loaded', () => {
    useOperator.setState({ status: null })
    render(<PhoneView />)
    expect(screen.getByText('Loading…')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Start operator' })).toBeNull()
  })

  it('shows a failed Start', () => {
    useOperator.setState({ status: { mode: 'edit', state: 'stopped' } as OperatorStatus, error: 'boom' })
    render(<PhoneView />)
    expect(screen.getByText('boom')).toBeTruthy()
  })

  it('passes the live screen rows to the footer, throttled, even when scrolled up', () => {
    vi.useFakeTimers()
    const rows = ['a', 'b', 'c', 'd', 'e']
    term.buffer.active = {
      length: rows.length,
      baseY: 2,
      viewportY: 0, // the user has scrolled to the top
      getLine: (i: number) => ({ translateToString: () => rows[i]! }),
    }
    const footer = vi.fn((lines: string[]) => <div>{lines.join('|')}</div>)
    render(<PhoneView footer={footer} />)
    const sock = termSockets()[0]!
    act(() => sock.onmessage?.({ data: new ArrayBuffer(0) }))
    act(() => {
      vi.advanceTimersByTime(200)
    })
    expect(screen.getByText('c|d|e')).toBeTruthy()
  })

  it('drops the old workflow menu when the slug switches', async () => {
    vi.useFakeTimers()
    const menu = ['Do you want to run it?', '❯ 1. Yes', '  2. No', '', 'Esc to cancel']
    term.rows = 5
    term.buffer.active = {
      length: 5,
      baseY: 0,
      viewportY: 0,
      getLine: (i: number) => ({ translateToString: () => menu[i]! }),
    }
    const sendKey = vi.spyOn(api, 'sendKey').mockResolvedValue(undefined as never)
    render(<PhoneView />)
    act(() => termSockets()[0]!.onmessage?.({ data: new ArrayBuffer(0) }))
    act(() => {
      vi.advanceTimersByTime(200)
    })
    expect(screen.getByRole('button', { name: 'Esc' })).toBeTruthy()
    // workflow B's screen has not arrived yet
    term.buffer.active = { length: 0, baseY: 0, viewportY: 0, getLine: () => undefined }
    act(() => useWorkflow.setState({ workflow: { slug: 'other', name: 'Other', nodes: [] } as unknown as Workflow }))
    expect(screen.queryByRole('button', { name: 'Esc' })).toBeNull()
    expect(screen.queryByRole('button', { name: /^1\s*Yes$/ })).toBeNull()
    expect(sendKey).not.toHaveBeenCalled()
    term.rows = 3
  })

  it('hides the choice buttons when the agent has no menus', async () => {
    vi.useFakeTimers()
    const menu = ['Do you want to run it?', '❯ 1. Yes', '  2. No', '', 'Esc to cancel']
    term.rows = 5
    term.buffer.active = {
      length: 5,
      baseY: 0,
      viewportY: 0,
      getLine: (i: number) => ({ translateToString: () => menu[i]! }),
    }
    useOperator.setState({ status: { mode: 'edit', state: 'idle', has_menus: false } as OperatorStatus })
    render(<PhoneView />)
    act(() => termSockets()[0]!.onmessage?.({ data: new ArrayBuffer(0) }))
    act(() => {
      vi.advanceTimersByTime(200)
    })
    expect(screen.queryByRole('button', { name: 'Esc' })).toBeNull()
    expect(screen.queryByRole('button', { name: /^1\s*Yes$/ })).toBeNull()
    term.rows = 3
  })

  it('test_start_shown_when_not_running', async () => {
    useOperator.setState({ status: { mode: 'edit', state: 'stopped' } as OperatorStatus })
    render(<PhoneView />)
    expect(termSockets()).toHaveLength(0)
    await userEvent.click(screen.getByRole('button', { name: 'Start operator' }))
    expect(start).toHaveBeenCalledWith('demo')
  })

  it('hides Start while the operator runs', () => {
    render(<PhoneView />)
    expect(screen.queryByRole('button', { name: 'Start operator' })).toBeNull()
  })

  it('opens a Display window with its buttons when the node waits for a click', async () => {
    vi.spyOn(api, 'nodeLastRun').mockResolvedValue(null)
    useRun.setState(initialRunData())
    useWindows.setState({ displays: [] })
    useWorkflow.setState({
      workflow: { slug: 'demo', name: 'Demo', nodes: [{ id: 'd1', type: 'display', title: 'Doc', position: { x: 0, y: 0 }, config: {} }] } as unknown as Workflow,
    })
    render(<PhoneView />)
    act(() => useRun.setState({ pendingInputs: [{ nodeId: 'd1', iteration: 1, prompt: 'Page 1', schema: { type: 'string', enum: ['previous', 'next'] } }] }))
    expect(await screen.findByRole('dialog', { name: 'Doc' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'next' })).toBeInTheDocument()
  })
})

describe('Listen while recording', () => {
  it('is disabled and the recording survives', async () => {
    class Rec {
      static isTypeSupported = () => true
      mimeType = 'audio/webm'
      state = 'inactive'
      ondataavailable: unknown = null
      onstop: unknown = null
      onerror: unknown = null
      start() {
        this.state = 'recording'
      }
      stop() {}
    }
    vi.stubGlobal('MediaRecorder', Rec)
    vi.stubGlobal('isSecureContext', true)
    Object.defineProperty(navigator, 'mediaDevices', {
      value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [{ stop: vi.fn(), addEventListener: vi.fn() }] }) },
      configurable: true,
    })
    vi.stubGlobal('speechSynthesis', { speak: vi.fn(), cancel: vi.fn(), getVoices: () => [] })
    vi.stubGlobal('SpeechSynthesisUtterance', function U() {})
    vi.spyOn(api, 'replies').mockResolvedValue([{ id: 1, at: Date.now() / 1000, text: 'Hi.', notable: true, causes: [] }])
    render(<PhoneView />)
    await userEvent.click(await screen.findByRole('button', { name: 'Record' }))
    await screen.findByText(/Tap to stop/)
    const listen = (await screen.findByRole('button', { name: /Listen/ })) as HTMLButtonElement
    expect(listen.disabled).toBe(true)
    await userEvent.click(listen)
    expect(screen.getByText(/Tap to stop/)).toBeTruthy()
  })
})

describe('PhoneView Files button', () => {
  const store = (id: string, title = '', config: Record<string, unknown> = {}) => ({
    id, type: 'storage', title, position: { x: 0, y: 0 }, config,
  })
  const withNodes = (...nodes: ReturnType<typeof store>[]) =>
    useWorkflow.setState({ workflow: { slug: 'demo', name: 'Demo', nodes } as unknown as Workflow })

  beforeEach(() => {
    vi.mocked(client.listStorage).mockReset().mockResolvedValue({
      files: [{ name: 'a.txt', size: 5, modified: 1000, kind: 'text' }], total: 1, cut: false,
    })
    globalThis.fetch = vi.fn().mockResolvedValue(new Response('hi')) as unknown as typeof fetch
  })

  it('is absent when the workflow has no Storage node', () => {
    render(<PhoneView footer={() => null} />)
    expect(screen.queryByRole('button', { name: 'Files' })).toBeNull()
  })

  it('opens the only Storage node at once, with uploads when it is managed', async () => {
    withNodes(store('st', 'Inbox'))
    render(<PhoneView footer={() => null} />)
    await userEvent.click(screen.getByRole('button', { name: 'Files' }))
    expect(screen.queryByRole('menu')).toBeNull()
    expect(await screen.findByText('a.txt')).toBeTruthy()
    expect(client.listStorage).toHaveBeenCalledWith('demo', 'st')
    expect(screen.getByRole('button', { name: 'Upload' })).toBeTruthy()
  })

  it('lists several Storage nodes, then shows the one picked; a folder node has no upload', async () => {
    withNodes(store('st', 'Inbox'), store('fo', 'Photos', { kind: 'folder' }))
    render(<PhoneView footer={() => null} />)
    await userEvent.click(screen.getByRole('button', { name: 'Files' }))
    expect(client.listStorage).not.toHaveBeenCalled()
    expect(screen.getByRole('menuitem', { name: 'Inbox' })).toBeTruthy()
    await userEvent.click(screen.getByRole('menuitem', { name: 'Photos' }))
    expect(await screen.findByText('a.txt')).toBeTruthy()
    expect(client.listStorage).toHaveBeenCalledWith('demo', 'fo')
    expect(screen.queryByRole('button', { name: 'Upload' })).toBeNull()
  })

  it('a server folder node shows its line, no upload and no file request', async () => {
    withNodes(store('sv', 'Site', { kind: 'server', server: 'srv', folder: 'site-content' }))
    render(<PhoneView footer={() => null} />)
    await userEvent.click(screen.getByRole('button', { name: 'Files' }))
    expect(await screen.findByText('On srv: site-content · read-only')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Upload' })).toBeNull()
    expect(client.listStorage).not.toHaveBeenCalled()
  })
})
