import type { OperatorReply } from './client'
import { signedSocket } from './signIn'
import { setDeviceRefusal } from '../store/device'
import type { HandedFile } from '../store/handed'
import type { Handoff } from '../store/shell'
import type { RunEvent, WorkflowChanged } from '../types'

/** `eof`: the server finished the stream; `gave_up`: reconnecting failed too many times. */
export type CloseReason = 'eof' | 'gave_up'

export interface RunConnection {
  close(): void
}

const RECONNECT_MS = 1000
const MAX_RECONNECTS = 10
const PING_MS = 20_000
const DEVICE_REFUSED = 4409
const DEVICE_FORGOTTEN = 4410

function wsBase(): string {
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${proto}//${window.location.host}`
}

export function runSocketUrl(runId: string, afterSeq: number): string {
  return `${wsBase()}/ws/runs/${encodeURIComponent(runId)}?after=${afterSeq}`
}

export function workflowSocketUrl(slug: string): string {
  return `${wsBase()}/ws/workflows/${encodeURIComponent(slug)}`
}

/** A handoff's terminal. A remote device carries its unlock; this machine needs none. */
export function shellSocketUrl(id: string, unlock: string | null): string {
  const base = `${wsBase()}/ws/shell/${encodeURIComponent(id)}`
  return unlock ? `${base}?unlock=${encodeURIComponent(unlock)}` : base
}

/** Not allowed (4409) or forgotten while open (4410): the app shows the waiting page; no retry.
 * A denied device finds out on the waiting page's first poll (the API says device_denied). */
function deviceClosed(code: number | undefined): boolean {
  if (code !== DEVICE_REFUSED && code !== DEVICE_FORGOTTEN) return false
  setDeviceRefusal('device_pending')
  return true
}

/** The super-operator's terminal. A remote device carries its unlock and asks to type; this machine needs neither. */
export function superTerminalSocketUrl(unlock: string | null = null): string {
  const base = `${wsBase()}/ws/super/terminal`
  return unlock ? `${base}?type=1&unlock=${encodeURIComponent(unlock)}` : base
}

export function terminalSocketUrl(slug: string): string {
  return `${wsBase()}/ws/operator/${encodeURIComponent(slug)}/terminal`
}

interface SocketOptions {
  /** Called on each (re)connect, so the URL can carry a resume cursor. */
  url: () => string
  /** A JSON object other than `eof`; returns true when it proves the link healthy. */
  onData: (data: object) => boolean
  onClose: (reason: CloseReason) => void
  /** Whether a `pong` reply proves the link healthy. */
  pongIsHealthy: boolean
  /** Called when a socket opens; `reconnect` is true after a drop (the stream may have gaps). */
  onOpen?: (reconnect: boolean) => void
}

/**
 * The shared socket lifecycle: a text `ping` every PING_MS, `eof` ends the stream, a drop
 * reconnects after RECONNECT_MS, and MAX_RECONNECTS drops with no healthy message in between give
 * up. `close()` ends it without calling `onClose`.
 */
function connectSocket({ url, onData, onClose, pongIsHealthy, onOpen }: SocketOptions): RunConnection {
  let attempts = 0
  let opened = 0
  let closed = false
  let ws: WebSocket | null = null
  let ping: ReturnType<typeof setInterval> | null = null
  let retry: ReturnType<typeof setTimeout> | null = null

  const clearTimers = () => {
    if (ping !== null) clearInterval(ping)
    if (retry !== null) clearTimeout(retry)
    ping = retry = null
  }

  const shut = () => {
    if (closed) return false
    closed = true
    clearTimers()
    ws?.close()
    return true
  }

  const open = () => {
    const sock = signedSocket(url())
    ws = sock
    sock.onopen = () => {
      ping = setInterval(() => sock.readyState === WebSocket.OPEN && sock.send('ping'), PING_MS)
      onOpen?.(opened > 0)
      opened += 1
    }
    sock.onmessage = (msg) => {
      if (msg.data === 'pong') {
        if (pongIsHealthy) attempts = 0
        return
      }
      let data: unknown
      try {
        data = JSON.parse(String(msg.data))
      } catch {
        return
      }
      if (!data || typeof data !== 'object') return
      if ((data as { type?: string }).type === 'eof') {
        if (shut()) onClose('eof')
        return
      }
      if (onData(data)) attempts = 0
    }
    sock.onclose = (ev?: CloseEvent) => {
      if (ping !== null) clearInterval(ping)
      ping = null
      if (closed || ws !== sock) return
      if (deviceClosed(ev?.code)) {
        shut()
        return
      }
      if (attempts >= MAX_RECONNECTS) {
        if (shut()) onClose('gave_up')
        return
      }
      attempts += 1
      retry = setTimeout(open, RECONNECT_MS)
    }
  }

  open()

  return {
    close() {
      shut()
    },
  }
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
  return connectSocket({
    url: () => runSocketUrl(runId, lastSeq),
    onData: (data) => {
      const event = data as RunEvent
      if (typeof event.seq !== 'number' || event.seq <= lastSeq) return false
      lastSeq = event.seq
      onEvent(event)
      return true
    },
    onClose,
    pongIsHealthy: false,
  })
}

/**
 * Streams `workflow_changed` messages for one workflow and reconnects without a cursor (the
 * stream has no replay). Any reply, `pong` included, proves the link healthy, so rare changes do
 * not starve the reconnect budget.
 */
export function connectWorkflow(
  slug: string,
  onChange: (m: WorkflowChanged) => void,
  onClose: (reason: CloseReason) => void,
  onReconnect?: () => void,
): RunConnection {
  return connectSocket({
    url: () => workflowSocketUrl(slug),
    onData: (data) => {
      const m = data as WorkflowChanged
      if (m.type === 'workflow_changed' && typeof m.revision === 'number' && m.workflow) onChange(m)
      return true
    },
    onClose,
    pongIsHealthy: true,
    onOpen: (reconnect) => {
      if (reconnect) onReconnect?.()
    },
  })
}

/**
 * Streams the operator's notable replies (`operator_reply`) from the workflow socket. This opens
 * its own socket rather than sharing the store's, which only forwards `workflow_changed`.
 * `onReconnect` fires after a drop, since the stream has no replay. After the reconnect budget
 * is spent it stops retrying and calls `onClose('gave_up')`.
 */
export function connectReplies(
  slug: string,
  onReply: (r: OperatorReply) => void,
  onReconnect?: () => void,
  onClose?: (reason: CloseReason) => void,
): RunConnection {
  return connectSocket({
    url: () => workflowSocketUrl(slug),
    onData: (data) => {
      const m = data as { type?: string; reply?: OperatorReply }
      if (m.type === 'operator_reply' && m.reply && typeof m.reply.id === 'number') onReply(m.reply)
      return true
    },
    onClose: (reason) => onClose?.(reason),
    pongIsHealthy: true,
    onOpen: (reconnect) => {
      if (reconnect) onReconnect?.()
    },
  })
}

/** Streams `file_handed` messages (a file the Operator shows the owner) from the workflow socket.
 * Like `connectReplies`, it opens its own socket; `onReconnect` fires after a drop, since there is no replay. */
export function connectHanded(
  slug: string,
  onFile: (f: HandedFile) => void,
  onReconnect?: () => void,
  onClose?: (reason: CloseReason) => void,
): RunConnection {
  return connectSocket({
    url: () => workflowSocketUrl(slug),
    onData: (data) => {
      const m = data as { type?: string; file?: HandedFile }
      if (m.type === 'file_handed' && m.file && typeof m.file.id === 'string') onFile(m.file)
      return true
    },
    onClose: (reason) => onClose?.(reason),
    pongIsHealthy: true,
    onOpen: (reconnect) => {
      if (reconnect) onReconnect?.()
    },
  })
}

/** Streams `shell_handoff` messages (a command the Operator handed over, or its new state) from the
 * workflow socket. The bus never carries the command. `onReconnect` fires after a drop (no replay). */
export function connectShellHandoffs(
  slug: string,
  onHandoff: (h: Handoff) => void,
  onReconnect?: () => void,
  onClose?: (reason: CloseReason) => void,
): RunConnection {
  return connectSocket({
    url: () => workflowSocketUrl(slug),
    onData: (data) => {
      const m = data as { type?: string; handoff?: Handoff }
      if (m.type === 'shell_handoff' && m.handoff && typeof m.handoff.id === 'string') onHandoff(m.handoff)
      return true
    },
    onClose: (reason) => onClose?.(reason),
    pongIsHealthy: true,
    onOpen: (reconnect) => {
      if (reconnect) onReconnect?.()
    },
  })
}

export const SHELL_LOCKED = 4423

export interface ShellSocket {
  keys(data: string): void
  resize(cols: number, rows: number): void
  close(): void
}

/**
 * A handoff's terminal: binary frames out are keystrokes, binary frames in are output, text
 * `{"size": [cols, rows]}` is the size the scrollback was drawn for. It never reconnects: 4409/4410
 * raise the waiting page, 4423 means the unlock lapsed (`onLocked`), anything else is `onClose`.
 */
export function openShellSocket(
  id: string,
  unlock: string | null,
  on: { output: (data: Uint8Array) => void; size: (cols: number, rows: number) => void; locked: () => void; closed: (code: number) => void },
): ShellSocket {
  const ws = signedSocket(shellSocketUrl(id, unlock))
  ws.binaryType = 'arraybuffer'
  const encoder = new TextEncoder()
  let done = false
  ws.onmessage = (m) => {
    if (typeof m.data === 'string') {
      try {
        const size = (JSON.parse(m.data) as { size?: [number, number] }).size
        if (size) on.size(size[0], size[1])
      } catch {
        // not ours
      }
    } else if (m.data instanceof ArrayBuffer) on.output(new Uint8Array(m.data))
  }
  ws.onclose = (ev?: CloseEvent) => {
    if (done) return
    done = true
    if (deviceClosed(ev?.code)) return
    if (ev?.code === SHELL_LOCKED) on.locked()
    else on.closed(ev?.code ?? 1006)
  }
  const ready = () => ws.readyState === WebSocket.OPEN
  return {
    keys: (data) => ready() && ws.send(encoder.encode(data)),
    resize: (cols, rows) => ready() && ws.send(JSON.stringify({ resize: [cols, rows] })),
    close: () => {
      done = true
      ws.close()
    },
  }
}
