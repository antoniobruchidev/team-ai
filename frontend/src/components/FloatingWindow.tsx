import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

// Shared by every open window; a pointerdown bumps the window above the rest.
let topZ = 0

// One fixed layer holds every window. Its own stacking context sits below the
// modal overlays (z-index 50), however many times windows are raised inside it.
function layer(): HTMLElement {
  let el = document.getElementById('fw-layer')
  if (!el) {
    el = document.createElement('div')
    el.id = 'fw-layer'
    document.body.appendChild(el)
  }
  return el
}

const HEADER_PX = 40
const CASCADE_PX = 24
const START_PX = 80

// Where the next window opens: 24px down and right of the last one, back at the start when it would leave the viewport.
let lastOpen: { left: number; top: number } | null = null
function nextOpenPosition(width = 480, height = 360, clamp = false) {
  let left = lastOpen ? lastOpen.left + CASCADE_PX : START_PX
  let top = lastOpen ? lastOpen.top + CASCADE_PX : START_PX
  if (left + width > window.innerWidth || top + height > window.innerHeight) {
    left = START_PX
    top = START_PX
  }
  if (clamp) {
    // a window given its size opens whole on screen when the viewport allows, else at the corner
    left = Math.max(0, Math.min(left, window.innerWidth - width))
    top = Math.max(0, Math.min(top, window.innerHeight - height))
  }
  return (lastOpen = { left, top })
}

export default function FloatingWindow({
  title,
  subtitle,
  onClose,
  className,
  collapse,
  actions,
  size,
  closeLabel = 'Close',
  closeTitle,
  children,
}: {
  title: string
  subtitle?: string
  onClose: () => void
  className?: string
  /** Phone only: adds a Collapse/Expand button; collapsed, the window shrinks to its header bar (the body stays mounted). */
  collapse?: { collapsed: boolean; onToggle: () => void; marked?: boolean }
  /** Extra header buttons, placed before the close button. */
  actions?: ReactNode
  /** The size the window opens at, only to place it so that it opens whole on screen. */
  size?: { w: number; h: number }
  /** The close button's text. */
  closeLabel?: string
  /** Tooltip for the close button. */
  closeTitle?: string
  children: ReactNode
}) {
  const [pos, setPos] = useState(() => nextOpenPosition(size?.w, size?.h, size !== undefined))
  const [z, setZ] = useState(() => ++topZ)
  const win = useRef<HTMLDivElement>(null)
  const drag = useRef<{ x: number; y: number; left: number; top: number } | null>(null)

  // focus on open so Escape works without a click first
  useEffect(() => win.current?.focus({ preventScroll: true }), [])

  const raise = (e: PointerEvent<HTMLElement>) => {
    setZ(++topZ)
    e.currentTarget.focus({ preventScroll: true })
  }
  const onKey = (e: KeyboardEvent<HTMLElement>) => {
    if (e.key === 'Escape') onClose()
  }
  const onDown = (e: PointerEvent<HTMLElement>) => {
    if ((e.target as HTMLElement).closest('button, [data-no-drag]')) return
    drag.current = { x: e.clientX, y: e.clientY, left: pos.left, top: pos.top }
    e.currentTarget.setPointerCapture?.(e.pointerId)
  }
  const onMove = (e: PointerEvent<HTMLElement>) => {
    const d = drag.current
    if (!d) return
    // keep the header, and its Close button, inside the viewport
    const maxLeft = Math.max(0, window.innerWidth - (win.current?.offsetWidth ?? 0))
    const left = Math.min(Math.max(d.left + e.clientX - d.x, 0), maxLeft)
    const top = Math.min(Math.max(d.top + e.clientY - d.y, 0), window.innerHeight - HEADER_PX)
    setPos({ left, top })
  }
  const onUp = () => {
    drag.current = null
  }

  return createPortal(
    <div
      ref={win}
      role="dialog"
      aria-label={title}
      className={`fw nokey${className ? ` ${className}` : ''}${collapse?.collapsed ? ' fw-collapsed' : ''}${collapse?.marked ? ' fw-marked' : ''}`}
      style={{ left: pos.left, top: pos.top, zIndex: z }}
      tabIndex={-1}
      onPointerDown={raise}
      onKeyDown={onKey}
    >
      <header className="fw-head" onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={onUp}>
        <span className="fw-title">{title}</span>
        {subtitle && <span className="fw-sub">{subtitle}</span>}
        {collapse && (
          <button type="button" className="fw-collapse" aria-expanded={!collapse.collapsed} onClick={collapse.onToggle}>
            {collapse.collapsed ? 'Expand' : 'Collapse'}
          </button>
        )}
        {actions}
        <button type="button" title={closeTitle} onClick={onClose}>{closeLabel}</button>
      </header>
      <div className="fw-body">{children}</div>
    </div>,
    layer(),
  )
}
