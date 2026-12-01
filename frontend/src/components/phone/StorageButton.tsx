import { useEffect, useRef, useState } from 'react'
import { useWorkflow } from '../../store/workflow'
import FloatingWindow from '../FloatingWindow'
import { ServerFolderLine } from '../storage/StorageBody'
import StorageView from '../storage/StorageView'

/** The phone's way into Storage nodes: one opens its files at once, several are listed first.
 *  Absent when the workflow has none. */
export default function StorageButton() {
  const sig = useWorkflow((s) => {
    const typeTitle = s.registry.find((t) => t.name === 'storage')?.title || 'storage'
    return JSON.stringify(
      (s.workflow?.nodes ?? []).filter((n) => n.type === 'storage').map((n) => [n.id, n.title || typeTitle, n.config.kind !== 'folder' && n.config.kind !== 'server', n.config.kind === 'server' ? [String(n.config.server ?? ''), String(n.config.folder ?? '')] : null]),
    )
  })
  const slug = useWorkflow((s) => s.workflow?.slug)
  const nodes = JSON.parse(sig) as [string, string, boolean, [string, string] | null][]
  const [open, setOpen] = useState(false)
  const [shown, setShown] = useState<string | null>(null)
  const ref = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [open])

  const current = nodes.find(([id]) => id === shown)
  if (nodes.length === 0 || !slug) return null
  const show = (id: string) => {
    setOpen(false)
    setShown(id)
  }
  return (
    <div className="wf-picker phone-displays" ref={ref}>
      <button
        type="button"
        className="wf-picker-button"
        onClick={() => (nodes.length === 1 ? show(nodes[0][0]) : setOpen((o) => !o))}
        aria-haspopup={nodes.length > 1 ? 'menu' : undefined}
        aria-expanded={nodes.length > 1 ? open : undefined}
      >
        Files
      </button>
      {open && (
        <div className="wf-picker-list" role="menu">
          {nodes.map(([id, title]) => (
            <button key={id} type="button" role="menuitem" className="wf-picker-item" onClick={() => show(id)}>
              <span className="wf-picker-name">{title}</span>
            </button>
          ))}
        </div>
      )}
      {current && (
        <FloatingWindow title={current[1]} onClose={() => setShown(null)}>
          {current[3] ? (
            <ServerFolderLine server={current[3][0]} folder={current[3][1]} />
          ) : (
            <StorageView key={`${slug}:${current[0]}`} slug={slug} nodeId={current[0]} managed={current[2]} />
          )}
        </FloatingWindow>
      )}
    </div>
  )
}
