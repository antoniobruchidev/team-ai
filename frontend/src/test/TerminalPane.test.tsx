import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import TerminalPane from '../components/TerminalPane'
import { useOperator } from '../store/operator'
import type { OperatorStatus } from '../types'

const term = vi.hoisted(() => ({
  write: vi.fn(),
  onData: vi.fn(),
  open: vi.fn(),
  dispose: vi.fn(),
  loadAddon: vi.fn(),
  attachCustomKeyEventHandler: vi.fn(),
  hasSelection: vi.fn(() => false),
  getSelection: vi.fn(() => ''),
  buffer: { active: { length: 0, getLine: ((): unknown => undefined) as (i: number) => unknown } },
  cols: 100,
  rows: 30,
}))

const clipboard = { writeText: vi.fn(() => Promise.resolve()) }

function setBuffer(lines: string[]) {
  term.buffer.active = {
    length: lines.length,
    getLine: (i: number) => ({ translateToString: () => lines[i] }),
  }
}

function keyHandler() {
  return term.attachCustomKeyEventHandler.mock.calls[0]![0] as (e: Partial<KeyboardEvent>) => boolean
}

vi.mock('@xterm/xterm', () => ({
  Terminal: function Terminal() {
    return term
  },
}))
vi.mock('@xterm/addon-fit', () => ({
  FitAddon: function FitAddon() {
    return { fit: () => {} }
  },
}))
vi.mock('@xterm/xterm/css/xterm.css', () => ({}))

class FakeSocket {
  static instances: FakeSocket[] = []
  static OPEN = 1
  OPEN = 1
  readyState = 1
  binaryType = ''
  onopen: (() => void) | null = null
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

const togglePane = vi.fn()

beforeEach(() => {
  vi.clearAllMocks()
  FakeSocket.instances = []
  vi.stubGlobal('WebSocket', FakeSocket)
  Object.defineProperty(navigator, 'clipboard', { value: clipboard, configurable: true })
  term.hasSelection.mockReturnValue(false)
  term.getSelection.mockReturnValue('')
  setBuffer([])
  useOperator.setState({
    status: { mode: 'edit', state: 'idle' } as OperatorStatus,
    paneOpen: true,
    togglePane,
  })
})

describe('TerminalPane', () => {
  it('sends a resize text frame on open and cleans up on unmount', () => {
    const { unmount } = render(<TerminalPane slug="example-loop" popout={false} />)
    const sock = FakeSocket.instances[0]!
    sock.onopen?.()
    expect(sock.send).toHaveBeenCalledWith(JSON.stringify({ resize: [100, 30] }))
    unmount()
    expect(sock.close).toHaveBeenCalled()
    expect(term.dispose).toHaveBeenCalled()
  })

  it('writes a notice when the socket closes', () => {
    render(<TerminalPane slug="example-loop" popout={false} />)
    FakeSocket.instances[0]!.onclose?.()
    expect(term.write).toHaveBeenCalledWith('\r\n[disconnected]\r\n')
  })

  it('pop-out loads and polls status, shows the mode, has only Copy', () => {
    const load = vi.fn()
    const startPolling = vi.fn()
    const stopPolling = vi.fn()
    useOperator.setState({ load, startPolling, stopPolling })
    const { unmount } = render(<TerminalPane slug="example-loop" popout />)
    expect(load).toHaveBeenCalledWith('example-loop')
    expect(startPolling).toHaveBeenCalledWith('example-loop')
    expect(screen.getByText('Operator · example-loop · edit')).toBeTruthy()
    expect(screen.getAllByRole('button').map((b) => b.textContent)).toEqual(['Copy'])
    unmount()
    expect(stopPolling).toHaveBeenCalled()
  })

  it('opens the terminal socket and shows the title', () => {
    render(<TerminalPane slug="example-loop" popout={false} />)
    expect(FakeSocket.instances).toHaveLength(1)
    expect(FakeSocket.instances[0]!.url).toMatch(/\/ws\/operator\/example-loop\/terminal$/)
    expect(FakeSocket.instances[0]!.binaryType).toBe('arraybuffer')
    expect(screen.getByText('Operator · example-loop · edit')).toBeTruthy()
  })

  it('states under the title how hard the mode switch is in 2a', () => {
    render(<TerminalPane slug="example-loop" popout={false} />)
    expect(screen.getByText(/^In 2a the operator runs as your OS user: .* becomes the owner\.$/)).toBeTruthy()
  })

  it('writes incoming binary frames to the terminal', () => {
    render(<TerminalPane slug="example-loop" popout={false} />)
    const buf = new Uint8Array([104, 105]).buffer
    FakeSocket.instances[0]!.onmessage?.({ data: buf })
    expect(term.write).toHaveBeenCalledWith(new Uint8Array([104, 105]))
  })

  it('sends typed input as a binary frame', () => {
    render(<TerminalPane slug="example-loop" popout={false} />)
    const cb = term.onData.mock.calls[0]![0] as (d: string) => void
    cb('ls')
    const sent = FakeSocket.instances[0]!.send.mock.calls.at(-1)![0]
    expect(Array.from(sent as ArrayLike<number>)).toEqual([108, 115])
  })

  it('Close toggles the pane', async () => {
    render(<TerminalPane slug="example-loop" popout={false} />)
    await userEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(togglePane).toHaveBeenCalled()
  })

  it('Copy copies the selection when there is one', async () => {
    term.hasSelection.mockReturnValue(true)
    term.getSelection.mockReturnValue('picked text')
    render(<TerminalPane slug="example-loop" popout={false} />)
    await userEvent.click(screen.getByRole('button', { name: 'Copy' }))
    expect(clipboard.writeText).toHaveBeenCalledWith('picked text')
    expect(await screen.findByRole('button', { name: 'Copied' })).toBeTruthy()
  })

  it('Copy copies the whole transcript without a selection, dropping trailing blank lines', async () => {
    setBuffer(['first', 'second', '', ''])
    render(<TerminalPane slug="example-loop" popout={false} />)
    await userEvent.click(screen.getByRole('button', { name: 'Copy' }))
    expect(clipboard.writeText).toHaveBeenCalledWith('first\nsecond')
  })

  it('Ctrl+C with a selection copies it and is not sent to the session', () => {
    term.hasSelection.mockReturnValue(true)
    term.getSelection.mockReturnValue('picked')
    render(<TerminalPane slug="example-loop" popout={false} />)
    expect(keyHandler()({ type: 'keydown', key: 'c', ctrlKey: true })).toBe(false)
    expect(clipboard.writeText).toHaveBeenCalledWith('picked')
  })

  it('Ctrl+C without a selection reaches the session as an interrupt', () => {
    render(<TerminalPane slug="example-loop" popout={false} />)
    expect(keyHandler()({ type: 'keydown', key: 'c', ctrlKey: true })).toBe(true)
    expect(clipboard.writeText).not.toHaveBeenCalled()
  })
})
