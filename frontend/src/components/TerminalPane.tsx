import { FitAddon } from '@xterm/addon-fit'
import { Terminal } from '@xterm/xterm'
import '@xterm/xterm/css/xterm.css'
import { useEffect, useRef, useState, type CSSProperties, type PointerEvent } from 'react'
import { terminalSocketUrl } from '../api/ws'
import { AGENT_LABEL, modeLimit, useOperator } from '../store/operator'

interface Box {
  x: number
  y: number
  w: number
  h: number
}

const DEFAULT_W = 720
const DEFAULT_H = 420
const MIN_W = 320
const MIN_H = 160

/** The scrollback as text, without the blank rows below the last output. */
function transcript(term: Terminal): string {
  const buf = term.buffer.active
  const lines: string[] = []
  for (let i = 0; i < buf.length; i++) {
    const row = buf.getLine(i)
    const text = row?.translateToString(true) ?? ''
    if (row?.isWrapped && lines.length) lines[lines.length - 1] += text // a soft wrap, not a newline
    else lines.push(text)
  }
  while (lines.length && !lines.at(-1)!.trim()) lines.pop()
  return lines.join('\n')
}

/** The text of an OSC 52 clipboard write, or null for a query or a malformed payload. */
function osc52Text(data: string): string | null {
  const payload = data.slice(data.indexOf(';') + 1)
  if (!data.includes(';') || !payload || payload === '?') return null
  try {
    return new TextDecoder().decode(Uint8Array.from(atob(payload), (c) => c.charCodeAt(0)))
  } catch {
    return null
  }
}

/** navigator.clipboard needs a secure context (localhost or tailscale serve); a plain-http LAN
 *  address falls back to the old copy command. */
async function copyText(text: string): Promise<void> {
  if (navigator.clipboard) return navigator.clipboard.writeText(text)
  const focused = document.activeElement as HTMLElement | null
  const area = document.createElement('textarea')
  area.value = text
  document.body.append(area)
  area.select()
  document.execCommand('copy')
  area.remove()
  focused?.focus() // give the keyboard back to the terminal
}

const SCREEN_THROTTLE_MS = 150

/** The live screen, top to bottom: the bottom page of the buffer, wherever the user has scrolled. */
function liveRows(term: Terminal): string[] {
  const buf = term.buffer.active
  const rows: string[] = []
  for (let i = buf.baseY; i < buf.baseY + term.rows; i++) {
    rows.push(buf.getLine(i)?.translateToString(true) ?? '')
  }
  return rows
}

interface TerminalPaneProps {
  slug: string
  popout: boolean
  /** Shows the session without sending keystrokes, and keeps the soft keyboard down. */
  readOnly?: boolean
  /** Fills its container instead of floating over the canvas. */
  fill?: boolean
  /** Called after output is written (at most every 150 ms) with the live screen rows. */
  onScreen?: (lines: string[]) => void
}

/** Floating window over the canvas showing the Operator's session (Claude Code, OpenCode or Codex). */
export default function TerminalPane({ slug, popout, readOnly, fill, onScreen }: TerminalPaneProps) {
  const onScreenRef = useRef(onScreen)
  useEffect(() => {
    onScreenRef.current = onScreen
  }, [onScreen])
  const mode = useOperator((s) => s.status?.mode)
  const status = useOperator((s) => s.status)
  const togglePane = useOperator((s) => s.togglePane)
  const rootRef = useRef<HTMLDivElement>(null)
  const bodyRef = useRef<HTMLDivElement>(null)
  const termRef = useRef<Terminal | null>(null)
  const [copied, setCopied] = useState(false)
  // null x/y: not moved yet, pinned to the bottom-right of the canvas
  const [box, setBox] = useState<Box | null>(null)
  const [size, setSize] = useState({ w: DEFAULT_W, h: DEFAULT_H })

  useEffect(() => {
    if (!popout) return
    const { load, startPolling, stopPolling } = useOperator.getState()
    void load(slug)
    startPolling(slug)
    return stopPolling
  }, [slug, popout])

  useEffect(() => {
    const body = bodyRef.current
    if (!body) return
    const term = new Terminal({ convertEol: false, fontSize: 12, theme: { background: '#15171c' } })
    const fit = new FitAddon()
    term.loadAddon(fit)
    term.open(body)
    termRef.current = term
    if (readOnly && term.textarea) {
      term.textarea.readOnly = true
      term.textarea.setAttribute('inputmode', 'none')
    }
    let disposed = false
    let screenTimer: ReturnType<typeof setTimeout> | null = null
    const scheduleScreen = () => {
      if (disposed || !onScreenRef.current || screenTimer !== null) return
      screenTimer = setTimeout(() => {
        screenTimer = null
        onScreenRef.current?.(liveRows(term))
      }, SCREEN_THROTTLE_MS)
    }
    // Claude Code draws its own selection and copies it with OSC 52 ("c;<base64>").
    term.parser.registerOscHandler(52, (data) => {
      const text = osc52Text(data)
      if (text !== null) void copyText(text)
      return true
    })
    const ws = new WebSocket(terminalSocketUrl(slug))
    ws.binaryType = 'arraybuffer'
    const encoder = new TextEncoder()

    // A read-only pane still reports its size on purpose: the PTY must match the active client's xterm.
    const sendSize = () => {
      if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ resize: [term.cols, term.rows] }))
    }
    // The scrollback was drawn for the session's size: fitting before it is replayed would garble it.
    let replayed = false
    const doFit = () => {
      if (!replayed) return
      try {
        fit.fit()
      } catch {
        return // container not laid out yet
      }
      sendSize()
    }

    ws.onclose = () => term.write('\r\n[disconnected]\r\n')
    ws.onmessage = (m) => {
      if (typeof m.data === 'string') {
        const size = (JSON.parse(m.data) as { size?: [number, number] }).size
        if (size) term.resize(size[0], size[1])
      } else if (m.data instanceof ArrayBuffer) {
        if (replayed) term.write(new Uint8Array(m.data), scheduleScreen)
        else
          term.write(new Uint8Array(m.data), () => {
            replayed = true // the first binary frame is the scrollback
            doFit()
            scheduleScreen()
          })
      }
    }
    if (!readOnly) {
      term.onData((d) => {
        if (ws.readyState === WebSocket.OPEN) ws.send(encoder.encode(d))
      })
    }
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(doFit)
    observer?.observe(body)

    return () => {
      disposed = true
      if (screenTimer !== null) clearTimeout(screenTimer)
      screenTimer = null
      observer?.disconnect()
      ws.onclose = null
      ws.close()
      term.dispose()
      termRef.current = null
    }
  }, [slug, readOnly])

  const copy = async () => {
    const term = termRef.current
    if (!term) return
    await copyText(transcript(term))
    setCopied(true)
    setTimeout(() => setCopied(false), 1500)
  }

  const drag = (e: PointerEvent<HTMLDivElement>) => {
    const root = rootRef.current
    const parent = root?.offsetParent
    if (popout || !root || !parent || (e.target as HTMLElement).closest('button')) return
    const start = box ?? {
      x: root.offsetLeft,
      y: root.offsetTop,
      w: size.w,
      h: size.h,
    }
    const sx = e.clientX
    const sy = e.clientY
    const title = e.currentTarget
    title.setPointerCapture?.(e.pointerId)
    const move = (ev: globalThis.PointerEvent) =>
      setBox({ ...start, x: start.x + ev.clientX - sx, y: start.y + ev.clientY - sy })
    const up = () => {
      title.removeEventListener('pointermove', move)
      title.removeEventListener('pointerup', up)
    }
    title.addEventListener('pointermove', move)
    title.addEventListener('pointerup', up)
  }

  const resize = (e: PointerEvent<HTMLDivElement>) => {
    const root = rootRef.current
    if (!root) return
    const start = { ...size }
    if (!box && root.offsetParent) setBox({ x: root.offsetLeft, y: root.offsetTop, ...size })
    const sx = e.clientX
    const sy = e.clientY
    const grip = e.currentTarget
    grip.setPointerCapture?.(e.pointerId)
    const move = (ev: globalThis.PointerEvent) =>
      setSize({
        w: Math.max(MIN_W, start.w + ev.clientX - sx),
        h: Math.max(MIN_H, start.h + ev.clientY - sy),
      })
    const up = () => {
      grip.removeEventListener('pointermove', move)
      grip.removeEventListener('pointerup', up)
    }
    grip.addEventListener('pointermove', move)
    grip.addEventListener('pointerup', up)
  }

  const style: CSSProperties = popout || fill
    ? {}
    : box
      ? { left: box.x, top: box.y, width: size.w, height: size.h }
      : { right: 16, bottom: 16, width: size.w, height: size.h }

  return (
    <div
      ref={rootRef}
      className={popout ? 'termpane popout' : fill ? 'termpane fill' : 'termpane'}
      style={style}
      onKeyDown={(e) => e.stopPropagation()}
    >
      {!fill && (
        <div className="termpane-title" onPointerDown={drag}>
          <span>{`Operator · ${slug} · ${mode ?? '…'}${status?.agent ? ` · ${AGENT_LABEL[status.agent]}` : ''}`}</span>
          <button onClick={() => void copy()} title="Copy the whole transcript (drag to copy a part)">
            {copied ? 'Copied' : 'Copy all'}
          </button>
          {!popout && (
            <button
              onClick={() =>
                window.open(`/?workflow=${encodeURIComponent(slug)}&pane=terminal`, '_blank')
              }
            >
              Pop out
            </button>
        )}
        {!popout && <button onClick={togglePane}>Close</button>}
      </div>
      )}
      {!fill && <div className="termpane-caption">{modeLimit(status)}</div>}
      <div className="termpane-body" ref={bodyRef} />
      {!popout && !fill && <div className="termpane-grip" onPointerDown={resize} />}
    </div>
  )
}
