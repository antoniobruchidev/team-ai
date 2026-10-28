import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { connectReplies, connectRun, connectWorkflow } from '../api/ws'
import type { Workflow } from '../types'

class FakeSocket {
  static OPEN = 1
  static all: FakeSocket[] = []
  readyState = 0
  sent: string[] = []
  onopen: (() => void) | null = null
  onmessage: ((m: { data: string }) => void) | null = null
  onclose: (() => void) | null = null
  url: string
  constructor(url: string) {
    this.url = url
    FakeSocket.all.push(this)
  }
  send(s: string) {
    this.sent.push(s)
  }
  close() {
    this.readyState = 3
  }
  open() {
    this.readyState = 1
    this.onopen?.()
  }
  receive(data: unknown) {
    this.onmessage?.({ data: typeof data === 'string' ? data : JSON.stringify(data) })
  }
  drop() {
    this.readyState = 3
    this.onclose?.()
  }
}

const last = () => FakeSocket.all[FakeSocket.all.length - 1]

const WF = {
  version: 1, name: 'W', slug: 'w', nodes: [], edges: [],
  settings: { concurrency: 1, max_iterations_per_node: 5 }, revision: 2,
} as Workflow

beforeEach(() => {
  vi.useFakeTimers()
  FakeSocket.all = []
  vi.stubGlobal('WebSocket', FakeSocket)
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('connectWorkflow', () => {
  it('forwards workflow_changed messages and ignores others', () => {
    const onChange = vi.fn()
    connectWorkflow('my wf', onChange, vi.fn())
    expect(last().url).toMatch(/\/ws\/workflows\/my%20wf$/)
    last().open()
    last().receive('pong')
    last().receive({ type: 'something_else' })
    const m = { type: 'workflow_changed', revision: 2, by: 'operator', workflow: WF }
    last().receive(m)
    expect(onChange).toHaveBeenCalledTimes(1)
    expect(onChange).toHaveBeenCalledWith(m)
  })

  it('pings, and closes as eof on an eof message', () => {
    const onClose = vi.fn()
    connectWorkflow('w', vi.fn(), onClose)
    last().open()
    vi.advanceTimersByTime(20_000)
    expect(last().sent).toEqual(['ping'])
    last().receive({ type: 'eof' })
    expect(onClose).toHaveBeenCalledWith('eof')
    last().drop()
    vi.advanceTimersByTime(5000)
    expect(FakeSocket.all).toHaveLength(1)
  })

  it('reconnects without a cursor and gives up after the reconnect budget', () => {
    const onClose = vi.fn()
    connectWorkflow('w', vi.fn(), onClose)
    for (let i = 0; i < 10; i++) {
      last().drop()
      vi.advanceTimersByTime(1000)
    }
    expect(FakeSocket.all).toHaveLength(11)
    expect(FakeSocket.all.every((s) => s.url.endsWith('/ws/workflows/w'))).toBe(true)
    expect(onClose).not.toHaveBeenCalled()
    last().drop()
    expect(onClose).toHaveBeenCalledWith('gave_up')
  })

  it('a pong refills the reconnect budget', () => {
    const onClose = vi.fn()
    connectWorkflow('w', vi.fn(), onClose)
    for (let i = 0; i < 10; i++) {
      last().drop()
      vi.advanceTimersByTime(1000)
    }
    last().receive('pong')
    last().drop()
    expect(onClose).not.toHaveBeenCalled()
  })

  it('close() stops reconnecting without calling onClose', () => {
    const onClose = vi.fn()
    const conn = connectWorkflow('w', vi.fn(), onClose)
    conn.close()
    last().drop()
    vi.advanceTimersByTime(5000)
    expect(FakeSocket.all).toHaveLength(1)
    expect(onClose).not.toHaveBeenCalled()
  })
})

describe('connectRun on the shared lifecycle', () => {
  it('resumes after the last seq and a pong does not refill the budget', () => {
    const onEvent = vi.fn()
    const onClose = vi.fn()
    connectRun('r1', 3, onEvent, onClose)
    expect(last().url).toMatch(/\/ws\/runs\/r1\?after=3$/)
    last().receive({ seq: 3, type: 'log' })
    last().receive({ seq: 4, type: 'log' })
    expect(onEvent).toHaveBeenCalledTimes(1)
    last().drop()
    vi.advanceTimersByTime(1000)
    expect(last().url).toMatch(/\?after=4$/)
    for (let i = 0; i < 9; i++) {
      last().drop()
      vi.advanceTimersByTime(1000)
    }
    last().receive('pong')
    last().drop()
    expect(onClose).toHaveBeenCalledWith('gave_up')
  })
})

describe('connectReplies', () => {
  it('passes operator_reply, ignores others, and stops retrying after gave_up', () => {
    const onReply = vi.fn()
    const onClose = vi.fn()
    connectReplies('w', onReply, undefined, onClose)
    last().receive({ type: 'workflow_changed' })
    last().receive({ type: 'operator_reply', reply: { id: 1, at: 2, text: 't', notable: true, causes: [] } })
    expect(onReply).toHaveBeenCalledTimes(1)
    for (let i = 0; i < 10; i++) {
      last().drop()
      vi.advanceTimersByTime(1000)
    }
    last().drop()
    expect(onClose).toHaveBeenCalledWith('gave_up')
    const n = FakeSocket.all.length
    vi.advanceTimersByTime(10_000)
    expect(FakeSocket.all).toHaveLength(n)
  })
})
