import type { RunEvent, WorkflowChanged } from '../types'

/** `eof`: the server finished the stream; `gave_up`: reconnecting failed too many times. */
export type CloseReason = 'eof' | 'gave_up'

export interface RunConnection {
  close(): void
}

const RECONNECT_MS = 1000
const MAX_RECONNECTS = 10
const PING_MS = 20_000

export function runSocketUrl(runId: string, afterSeq: number): string {
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${proto}//${window.location.host}/ws/runs/${encodeURIComponent(runId)}?after=${afterSeq}`
}

/**
 * Streams a run's events: replay of everything after `afterSeq`, then live events.
 * Reconnects (resuming after the last seq seen) when the socket drops before `eof`.
 */
export function connectRun(
  runId: string,
  afterSeq: number,
  onEvent: (e: RunEvent) => void,
  onClose: (reason: CloseReason) => void,
): RunConnection {
  let lastSeq = afterSeq
  let attempts = 0
  let closed = false
  let ws: WebSocket | null = null
  let ping: ReturnType<typeof setInterval> | null = null
  let retry: ReturnType<typeof setTimeout> | null = null

  const clearTimers = () => {
    if (ping !== null) clearInterval(ping)
    if (retry !== null) clearTimeout(retry)
    ping = retry = null
  }

  const finish = (reason: CloseReason) => {
    if (closed) return
    closed = true
    clearTimers()
    ws?.close()
    onClose(reason)
  }

  const open = () => {
    const sock = new WebSocket(runSocketUrl(runId, lastSeq))
    ws = sock
    sock.onopen = () => {
      ping = setInterval(() => sock.readyState === WebSocket.OPEN && sock.send('ping'), PING_MS)
    }
    sock.onmessage = (msg) => {
      if (msg.data === 'pong') return
      let data: unknown
      try {
        data = JSON.parse(String(msg.data))
      } catch {
        return
      }
      if (!data || typeof data !== 'object') return
      if ((data as { type?: string }).type === 'eof') {
        finish('eof')
        return
      }
      const event = data as RunEvent
      if (typeof event.seq !== 'number' || event.seq <= lastSeq) return
      attempts = 0
      lastSeq = event.seq
      onEvent(event)
    }
    sock.onclose = () => {
      if (ping !== null) clearInterval(ping)
      ping = null
      if (closed || ws !== sock) return
      if (attempts >= MAX_RECONNECTS) {
        finish('gave_up')
        return
      }
      attempts += 1
      retry = setTimeout(open, RECONNECT_MS)
    }
  }

  open()

  return {
    close() {
      if (closed) return
      closed = true
      clearTimers()
      ws?.close()
    },
  }
}

export function workflowSocketUrl(slug: string): string {
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${proto}//${window.location.host}/ws/workflows/${encodeURIComponent(slug)}`
}

/**
 * Streams `workflow_changed` messages for one workflow. Pings like `connectRun` and reconnects
 * (without a cursor: the stream has no replay) when the socket drops; any message, `pong`
 * included, proves the link healthy and resets the reconnect budget.
 */
export function connectWorkflow(
  slug: string,
  onChange: (m: WorkflowChanged) => void,
  onClose: (reason: CloseReason) => void,
): RunConnection {
  let attempts = 0
  let closed = false
  let ws: WebSocket | null = null
  let ping: ReturnType<typeof setInterval> | null = null
  let retry: ReturnType<typeof setTimeout> | null = null

  const clearTimers = () => {
    if (ping !== null) clearInterval(ping)
    if (retry !== null) clearTimeout(retry)
    ping = retry = null
  }

  const finish = (reason: CloseReason) => {
    if (closed) return
    closed = true
    clearTimers()
    ws?.close()
    onClose(reason)
  }

  const open = () => {
    const sock = new WebSocket(workflowSocketUrl(slug))
    ws = sock
    sock.onopen = () => {
      ping = setInterval(() => sock.readyState === WebSocket.OPEN && sock.send('ping'), PING_MS)
    }
    sock.onmessage = (msg) => {
      attempts = 0
      if (msg.data === 'pong') return
      let data: unknown
      try {
        data = JSON.parse(String(msg.data))
      } catch {
        return
      }
      if (!data || typeof data !== 'object') return
      const type = (data as { type?: string }).type
      if (type === 'eof') {
        finish('eof')
        return
      }
      const m = data as WorkflowChanged
      if (type !== 'workflow_changed' || typeof m.revision !== 'number' || !m.workflow) return
      onChange(m)
    }
    sock.onclose = () => {
      if (ping !== null) clearInterval(ping)
      ping = null
      if (closed || ws !== sock) return
      if (attempts >= MAX_RECONNECTS) {
        finish('gave_up')
        return
      }
      attempts += 1
      retry = setTimeout(open, RECONNECT_MS)
    }
  }

  open()

  return {
    close() {
      if (closed) return
      closed = true
      clearTimers()
      ws?.close()
    },
  }
}
