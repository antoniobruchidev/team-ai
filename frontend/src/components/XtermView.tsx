import { FitAddon } from '@xterm/addon-fit'
import { Terminal } from '@xterm/xterm'
import '@xterm/xterm/css/xterm.css'
import { useEffect, useRef } from 'react'

/** What the owner of an `XtermView` drives: write output, size it, and hear keystrokes. */
export interface Xterm {
  write: (data: Uint8Array, done?: () => void) => void
  resize: (cols: number, rows: number) => void
  /** Fits the terminal to its box; the new size, or null when the box is not laid out yet. */
  fit: () => [number, number] | null
  onData: (cb: (data: string) => void) => void
}

/**
 * An xterm in a box (the terminal setup and fit logic, as in `TerminalPane`, which keeps its own).
 * `onOpen` runs once the terminal exists and may return a cleanup; `onBoxResize` runs when the box
 * changes size. `readOnly` keeps the keyboard down; the caller still decides what a keystroke does.
 */
export default function XtermView({
  onOpen,
  onBoxResize,
  readOnly,
  className,
}: {
  onOpen: (t: Xterm) => (() => void) | void
  onBoxResize?: () => void
  readOnly?: boolean
  className?: string
}) {
  const bodyRef = useRef<HTMLDivElement>(null)
  const termRef = useRef<Terminal | null>(null)
  const onOpenRef = useRef(onOpen)
  const onResizeRef = useRef(onBoxResize)
  useEffect(() => {
    onOpenRef.current = onOpen
    onResizeRef.current = onBoxResize
  }, [onOpen, onBoxResize])

  useEffect(() => {
    const body = bodyRef.current
    if (!body) return
    const term = new Terminal({ convertEol: false, fontSize: 12, theme: { background: '#15171c' } })
    const fit = new FitAddon()
    term.loadAddon(fit)
    term.open(body)
    termRef.current = term
    const done = onOpenRef.current({
      write: (data, cb) => term.write(data, cb),
      resize: (cols, rows) => term.resize(cols, rows),
      fit: () => {
        try {
          fit.fit()
        } catch {
          return null // container not laid out yet
        }
        return [term.cols, term.rows]
      },
      onData: (cb) => {
        term.onData(cb)
      },
    })
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => onResizeRef.current?.())
    observer?.observe(body)
    return () => {
      observer?.disconnect()
      done?.()
      term.dispose()
      termRef.current = null
    }
    // one terminal for the life of the view; the caller remounts it (a key) for a new stream
  }, [])

  useEffect(() => {
    const ta = termRef.current?.textarea
    if (!ta) return
    ta.readOnly = !!readOnly
    if (readOnly) ta.setAttribute('inputmode', 'none')
    else ta.removeAttribute('inputmode')
  }, [readOnly])

  // Keys typed in the terminal (Escape included) are the terminal's, not the window's.
  return <div className={className} ref={bodyRef} onKeyDown={(e) => e.stopPropagation()} />
}
