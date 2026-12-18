import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import TerminalPane from '../components/TerminalPane'
import { NO_OS_USER_NOTE, useOperator } from '../store/operator'
import type { OperatorStatus } from '../types'

const fit = vi.hoisted(() => vi.fn())
const term = vi.hoisted(() => ({
  write: vi.fn((_data: unknown, done?: () => void) => done?.()),
  resize: vi.fn(),
  onData: vi.fn(),
  open: vi.fn(),
  dispose: vi.fn(),
  loadAddon: vi.fn(),
  parser: { registerOscHandler: vi.fn() },
  buffer: { active: { length: 0, getLine: ((): unknown => undefined) as (i: number) => unknown } },
  cols: 100,
  rows: 30,
}))

const clipboard = { writeText: vi.fn(() => Promise.resolve()) }

/** Rows of the buffer; a row starting with '~' continues the one above (a soft wrap). */
function setBuffer(rows: string[]) {
  term.buffer.active = {
    length: rows.length,
    getLine: (i: number) => ({
      isWrapped: rows[i]!.startsWith('~'),
      translateToString: () => rows[i]!.replace(/^~/, ''),
    }),
  }
}

function osc52() {
  const call = term.parser.registerOscHandler.mock.calls.find((c) => c[0] === 52)!
  return call[1] as (data: string) => boolean
}

function b64(text: string) {
  return btoa(String.fromCharCode(...new TextEncoder().encode(text)))
}

vi.mock('@xterm/xterm', () => ({
  Terminal: function Terminal() {
    return term
  },
}))
vi.mock('@xterm/addon-fit', () => ({
  FitAddon: function FitAddon() {
    return { fit }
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
  setBuffer([])
  useOperator.setState({
    status: { mode: 'edit', state: 'idle' } as OperatorStatus,
    paneOpen: true,
    togglePane,
  })
})

describe('TerminalPane', () => {
  it('reports a lapsed shell unlock instead of writing disconnected', () => {
    const onLocked = vi.fn()
    render(<TerminalPane slug="super" popout={false} socketUrl="ws://x/ws/super/terminal" onLocked={onLocked} />)
    const close = FakeSocket.instances[0]!.onclose as unknown as (e: { code: number }) => void
    term.write.mockClear()
    close({ code: 4423 })
    expect(onLocked).toHaveBeenCalledTimes(1)
    expect(term.write).not.toHaveBeenCalled()
    close({ code: 1006 })
    expect(onLocked).toHaveBeenCalledTimes(1)
    expect(term.write).toHaveBeenCalledWith(expect.stringContaining('[disconnected]'))
  })

  it('replays the scrollback at the size it was drawn for, then fits and sends its own size', () => {
    const { unmount } = render(<TerminalPane slug="example-loop" popout={false} />)
    const sock = FakeSocket.instances[0]!
    sock.onopen?.()
    expect(sock.send).not.toHaveBeenCalled() // nothing is fitted before the replay
    sock.onmessage?.({ data: JSON.stringify({ size: [91, 33] }) })
    expect(term.resize).toHaveBeenCalledWith(91, 33)
    fit.mockClear()
    sock.onmessage?.({ data: new Uint8Array([104, 105]).buffer })
    expect(term.resize.mock.invocationCallOrder[0]).toBeLessThan(term.write.mock.invocationCallOrder.at(-1)!)
    expect(fit).toHaveBeenCalled()
    expect(sock.send).toHaveBeenCalledWith(JSON.stringify({ resize: [100, 30] }))
    unmount()
    expect(sock.close).toHaveBeenCalled()
    expect(term.dispose).toHaveBeenCalled()
  })

  it('fits after the scrollback when the server sends no size', () => {
    render(<TerminalPane slug="example-loop" popout={false} />)
    const sock = FakeSocket.instances[0]!
    sock.onopen?.()
    sock.onmessage?.({ data: new ArrayBuffer(0) })
    expect(term.resize).not.toHaveBeenCalled()
    expect(sock.send).toHaveBeenCalledWith(JSON.stringify({ resize: [100, 30] }))
  })

  it('writes a notice when the socket closes', () => {
    render(<TerminalPane slug="example-loop" popout={false} />)
    FakeSocket.instances[0]!.onclose?.()
    expect(term.write).toHaveBeenCalledWith('\r\n[disconnected]\r\n')
  })

  it('pop-out loads and polls status, shows the mode, has only Copy all', () => {
    const load = vi.fn()
    const startPolling = vi.fn()
    const stopPolling = vi.fn()
    useOperator.setState({ load, startPolling, stopPolling })
    const { unmount } = render(<TerminalPane slug="example-loop" popout />)
    expect(load).toHaveBeenCalledWith('example-loop')
    expect(startPolling).toHaveBeenCalledWith('example-loop')
    expect(screen.getByText('Operator · example-loop · edit')).toBeTruthy()
    expect(screen.getAllByRole('button').map((b) => b.textContent)).toEqual(['Copy all'])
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

  it('states under the title that the Operator has no OS user set up', () => {
    render(<TerminalPane slug="example-loop" popout={false} />)
    expect(screen.getByText(NO_OS_USER_NOTE)).toBeTruthy()
  })

  it('writes incoming binary frames to the terminal', () => {
    render(<TerminalPane slug="example-loop" popout={false} />)
    const buf = new Uint8Array([104, 105]).buffer
    FakeSocket.instances[0]!.onmessage?.({ data: buf })
    expect(term.write).toHaveBeenCalledWith(new Uint8Array([104, 105]), expect.any(Function))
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

  it('Copy all copies the whole transcript, dropping trailing blank lines', async () => {
    setBuffer(['first', 'second', '', ''])
    render(<TerminalPane slug="example-loop" popout={false} />)
    await userEvent.click(screen.getByRole('button', { name: 'Copy all' }))
    expect(clipboard.writeText).toHaveBeenCalledWith('first\nsecond')
    expect(await screen.findByRole('button', { name: 'Copied' })).toBeTruthy()
  })

  it('Copy all joins rows the terminal only wrapped', async () => {
    setBuffer(['a long line that', '~ the pane wrapped', 'next line'])
    render(<TerminalPane slug="example-loop" popout={false} />)
    await userEvent.click(screen.getByRole('button', { name: 'Copy all' }))
    expect(clipboard.writeText).toHaveBeenCalledWith('a long line that the pane wrapped\nnext line')
  })

  it("copies what the session selects, sent as OSC 52", () => {
    render(<TerminalPane slug="example-loop" popout={false} />)
    expect(osc52()(`c;${b64('héllo wörld')}`)).toBe(true)
    expect(clipboard.writeText).toHaveBeenCalledWith('héllo wörld')
  })

  it('ignores an OSC 52 clipboard query and a malformed payload', () => {
    render(<TerminalPane slug="example-loop" popout={false} />)
    expect(osc52()('c;?')).toBe(true)
    expect(osc52()('c;not base64!')).toBe(true)
    expect(osc52()('nonsense')).toBe(true)
    expect(clipboard.writeText).not.toHaveBeenCalled()
  })
})
