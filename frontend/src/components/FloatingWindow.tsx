import { useRef, useState, type PointerEvent, type ReactNode } from 'react'

// Shared by every open window; a pointerdown bumps the window above the rest.
let topZ = 40

export default function FloatingWindow({
  title,
  subtitle,
  onClose,
  className,
  children,
}: {
  title: string
  subtitle?: string
  onClose: () => void
  className?: string
  children: ReactNode
}) {
  const [pos, setPos] = useState({ left: 80, top: 80 })
  const [z, setZ] = useState(() => ++topZ)
  const drag = useRef<{ x: number; y: number; left: number; top: number } | null>(null)

  const raise = () => setZ(++topZ)
  const onDown = (e: PointerEvent<HTMLElement>) => {
    if ((e.target as HTMLElement).closest('button')) return
    drag.current = { x: e.clientX, y: e.clientY, left: pos.left, top: pos.top }
    e.currentTarget.setPointerCapture?.(e.pointerId)
  }
  const onMove = (e: PointerEvent<HTMLElement>) => {
    const d = drag.current
    if (d) setPos({ left: d.left + e.clientX - d.x, top: d.top + e.clientY - d.y })
  }
  const onUp = () => {
    drag.current = null
  }

  return (
    <div
      role="dialog"
      aria-label={title}
      className={`fw${className ? ` ${className}` : ''}`}
      style={{ left: pos.left, top: pos.top, zIndex: z }}
      onPointerDown={raise}
    >
      <header className="fw-head" onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={onUp}>
        <span className="fw-title">{title}</span>
        {subtitle && <span className="fw-sub">{subtitle}</span>}
        <button type="button" onClick={onClose}>Close</button>
      </header>
      <div className="fw-body">{children}</div>
    </div>
  )
}
