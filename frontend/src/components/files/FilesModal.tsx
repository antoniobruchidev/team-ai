import { useEffect, useRef } from 'react'
import { useHanded } from '../../store/handed'

/** The list of handed files, newest first. Picking one closes the list and opens its window. */
export default function FilesModal({ onClose }: { onClose: () => void }) {
  const files = useHanded((s) => s.files)
  const ref = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const onDown = (e: MouseEvent) => {
      if (!ref.current?.parentElement?.contains(e.target as Node)) onClose()
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [onClose])

  return (
    <div className="runs-list files-list" role="menu" ref={ref}>
      {files.length === 0 && <div className="runs-empty">Nothing handed to you yet.</div>}
      {files.map((f) => (
        <button
          key={f.id}
          type="button"
          role="menuitem"
          className="runs-item files-item"
          onClick={() => {
            onClose()
            useHanded.getState().openFile(f.id)
          }}
        >
          <span className="files-main">
            <span className="files-title">{f.title}</span>
            <span className="files-path">{f.path}</span>
          </span>
          <span className="pill files-kind">{f.kind}</span>
        </button>
      ))}
    </div>
  )
}
