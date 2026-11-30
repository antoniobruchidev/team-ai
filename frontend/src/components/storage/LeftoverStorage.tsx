import { useCallback, useEffect, useState } from 'react'
import { useWindows } from '../../store/windows'
import { apiMessage, deleteLeftoverStorage, listLeftoverStorage } from '../../api/client'
import type { LeftoverStorage as Leftover } from '../../types'
import { humanSize } from './StorageView'

/** Storage folders no workflow node owns any more (a node removed, a workflow deleted), each with a Delete. */
export default function LeftoverStorage({ onClose }: { onClose: () => void }) {
  const [rows, setRows] = useState<Leftover[] | null>(null)
  const [error, setError] = useState<string | null>(null)

  const refresh = useCallback(async () => {
    try {
      setRows(await listLeftoverStorage())
      setError(null)
    } catch (err) {
      setError(`Could not list the leftover storage: ${apiMessage(err)}`)
    }
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  const remove = async (row: Leftover) => {
    if (!window.confirm(`Delete the files of ${row.node_id} (${humanSize(row.size)})? This cannot be undone.`)) return
    try {
      await deleteLeftoverStorage(row.slug, row.node_id)
    } catch (err) {
      setError(`Could not delete: ${apiMessage(err)}`)
      return
    }
    await refresh()
  }

  return (
    <div className="hid-overlay">
      <div className="hid-dialog" role="dialog" aria-modal="true" aria-label="Leftover storage">
        <div className="hid-head">Leftover storage</div>
        {rows?.length === 0 && <div className="insp-muted">No leftover storage.</div>}
        {rows?.map((r) => (
          <div key={`${r.slug}/${r.node_id}`} className="storage-meta">
            <span className="storage-name" title={`${r.slug} / ${r.node_id}`}>{r.slug} / {r.node_id}</span>
            <span className="storage-size">{humanSize(r.size)}</span>
            <button type="button" onClick={() => void remove(r)}>Delete</button>
          </div>
        ))}
        {error && <div className="sf-error">{error}</div>}
        <div className="hid-actions">
          <button type="button" className="pp-quiet" onClick={onClose}>Close</button>
        </div>
      </div>
    </div>
  )
}

/** The dialog while the workflow menu's `Storage…` has it open. */
export function LeftoverStorageHost() {
  const open = useWindows((s) => s.leftoverOpen)
  const set = useWindows((s) => s.setLeftoverOpen)
  return open ? <LeftoverStorage onClose={() => set(false)} /> : null
}
