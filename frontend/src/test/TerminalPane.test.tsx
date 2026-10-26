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
  cols: 100,
  rows: 30,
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
  useOperator.setState({
    status: { mode: 'edit', state: 'idle' } as OperatorStatus,
    paneOpen: true,
    togglePane,
  })
})

describe('TerminalPane', () => {
  it('opens the terminal socket and shows the title', () => {
    render(<TerminalPane slug="example-loop" popout={false} />)
    expect(FakeSocket.instances).toHaveLength(1)
    expect(FakeSocket.instances[0]!.url).toMatch(/\/ws\/operator\/example-loop\/terminal$/)
    expect(FakeSocket.instances[0]!.binaryType).toBe('arraybuffer')
    expect(screen.getByText('Operator · example-loop · edit')).toBeTruthy()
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
})
