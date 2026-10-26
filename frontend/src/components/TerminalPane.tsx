import { FitAddon } from '@xterm/addon-fit'
import { Terminal } from '@xterm/xterm'
import '@xterm/xterm/css/xterm.css'
import { useEffect, useRef, useState, type CSSProperties, type PointerEvent } from 'react'
import { terminalSocketUrl } from '../api/ws'
import { modeLimit, useOperator } from '../store/operator'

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

/** Floating window over the canvas showing the operator's Claude Code session. */
export default function TerminalPane({ slug, popout }: { slug: string; popout: boolean }) {
  const mode = useOperator((s) => s.status?.mode)
  const status = useOperator((s) => s.status)
  const togglePane = useOperator((s) => s.togglePane)
  const rootRef = useRef<HTMLDivElement>(null)
  const bodyRef = useRef<HTMLDivElement>(null)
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
    const ws = new WebSocket(terminalSocketUrl(slug))
    ws.binaryType = 'arraybuffer'
    const encoder = new TextEncoder()

    const sendSize = () => {
      if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ resize: [term.cols, term.rows] }))
    }
    const doFit = () => {
      try {
        fit.fit()
      } catch {
        return // container not laid out yet
      }
      sendSize()
    }

    ws.onopen = doFit
    ws.onclose = () => term.write('\r\n[disconnected]\r\n')
    ws.onmessage = (m) => {
      if (m.data instanceof ArrayBuffer) term.write(new Uint8Array(m.data))
    }
    term.onData((d) => {
      if (ws.readyState === WebSocket.OPEN) ws.send(encoder.encode(d))
    })
    doFit()
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(doFit)
    observer?.observe(body)

    return () => {
      observer?.disconnect()
      ws.onclose = null
      ws.close()
      term.dispose()
    }
  }, [slug])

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

  const style: CSSProperties = popout
    ? {}
    : box
      ? { left: box.x, top: box.y, width: size.w, height: size.h }
      : { right: 16, bottom: 16, width: size.w, height: size.h }

  return (
    <div
      ref={rootRef}
      className={popout ? 'termpane popout' : 'termpane'}
      style={style}
      onKeyDown={(e) => e.stopPropagation()}
    >
      <div className="termpane-title" onPointerDown={drag}>
        <span>{`Operator · ${slug} · ${mode ?? '…'}`}</span>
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
      <div className="termpane-caption">{modeLimit(status)}</div>
      <div className="termpane-body" ref={bodyRef} />
      {!popout && <div className="termpane-grip" onPointerDown={resize} />}
    </div>
  )
}
