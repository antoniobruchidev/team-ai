import { useEffect, useRef, useState } from 'react'
import { useWindows } from '../../store/windows'
import { useWorkflow } from '../../store/workflow'

/** The phone's stand-in for clicking a Display card: one Display node opens at once, several are listed.
 *  Absent when the workflow has none. */
export default function DisplayButton() {
  const sig = useWorkflow((s) => {
    const typeTitle = s.registry.find((t) => t.name === 'display')?.title || 'display'
    return JSON.stringify((s.workflow?.nodes ?? []).filter((n) => n.type === 'display').map((n) => [n.id, n.title || typeTitle]))
  })
  const displays = JSON.parse(sig) as [string, string][]
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [open])

  if (displays.length === 0) return null
  const show = (id: string) => {
    setOpen(false)
    useWindows.getState().openDisplay(id)
  }
  return (
    <div className="wf-picker phone-displays" ref={ref}>
      <button
        type="button"
        className="wf-picker-button"
        onClick={() => (displays.length === 1 ? show(displays[0][0]) : setOpen((o) => !o))}
        aria-haspopup={displays.length > 1 ? 'menu' : undefined}
        aria-expanded={displays.length > 1 ? open : undefined}
      >
        Display
      </button>
      {open && (
        <div className="wf-picker-list" role="menu">
          {displays.map(([id, title]) => (
            <button key={id} type="button" role="menuitem" className="wf-picker-item" onClick={() => show(id)}>
              <span className="wf-picker-name">{title}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
