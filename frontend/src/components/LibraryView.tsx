import { useEffect, useState } from 'react'
import { ApiError, api } from '../api/client'
import { useLibrary } from '../store/library'
import { useWorkflow } from '../store/workflow'
import type { LibraryRow } from '../types'
import { ReadOnlyCode, SideBySide } from './Proposals'

const message = (err: unknown) => (err instanceof Error ? err.message : String(err))

/** A version's source, or its diff against the version a proposal replaced. */
function VersionCode({ row }: { row: LibraryRow }) {
  const replaces = row.proposal?.replaces ?? null
  const [code, setCode] = useState<{ now: string; was: string | null } | 'failed' | null>(null)
  useEffect(() => {
    let live = true
    Promise.all([
      api.libraryVersion(row.name, row.version),
      replaces == null ? null : api.libraryVersion(row.name, replaces).catch(() => null),
    ]).then(
      ([now, was]) => live && setCode({ now: now.spec.code, was: was?.spec.code ?? null }),
      () => live && setCode('failed'),
    )
    return () => {
      live = false
    }
  }, [row.name, row.version, replaces])
  if (code === null) return <div className="insp-muted">loading…</div>
  if (code === 'failed') return <div className="sf-error">The code could not be loaded.</div>
  if (code.was === null) return <ReadOnlyCode text={code.now} />
  return <SideBySide before={code.was} after={code.now} from={`v${replaces} (replaced)`} to={`v${row.version}`} />
}

function Version({ row, onDeleted }: { row: LibraryRow; onDeleted: () => Promise<void> }) {
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [showCode, setShowCode] = useState(false)
  const used = row.used_by.length > 0
  const why = row.proposal?.case

  const remove = async () => {
    setBusy(true)
    setError(null)
    try {
      await api.deleteLibraryVersion(row.name, row.version)
      await onDeleted()
    } catch (err) {
      const usedBy = err instanceof ApiError && err.status === 409 ? (err.detail as { used_by?: string[] } | null)?.used_by : null
      setError(usedBy ? `in use by ${usedBy.join(', ')}` : message(err))
      if (usedBy) await onDeleted() // the list was stale
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="lv-version">
      <div className="lv-head">
        <span className="lv-title">{`${row.title} v${row.version}`}</span>
        <span className="chip">{row.effect}</span>
      </div>
      <div className="insp-muted">{row.description}</div>
      <dl className="pp-facts">
        <dt>Secrets</dt>
        <dd>
          {row.secrets.length
            ? row.secrets.map((s) => <div key={s.name}>{s.set ? s.name : `${s.name} (not set)`}</div>)
            : 'none'}
        </dd>
        <dt>Packages</dt>
        <dd>{row.packages.length ? row.packages.map((p) => <div key={p}>{p}</div>) : 'none'}</dd>
        <dt>Used by</dt>
        <dd>{used ? row.used_by.join(', ') : 'not used'}</dd>
        <dt>Last ran</dt>
        <dd>{row.last_ran == null ? 'never ran' : new Date(row.last_ran * 1000).toLocaleString()}</dd>
      </dl>
      {why && (
        <div className="lv-case">
          <div className="insp-muted">{`proposed by ${row.proposed_by}, reach: ${why.reach}`}</div>
          <div className="pp-why">{why.why}</div>
        </div>
      )}
      {showCode && (
        <div className="pp-code">
          <VersionCode row={row} />
        </div>
      )}
      {error && <div className="sf-error">{error}</div>}
      <div className="lv-actions">
        <button type="button" className="pp-quiet" onClick={() => setShowCode(!showCode)}>
          {showCode ? 'Hide code' : 'Show code'}
        </button>
        <button type="button" className="pp-reject" disabled={used || busy} title={used ? 'In use' : undefined} onClick={remove}>
          Delete
        </button>
      </div>
    </div>
  )
}

/** Every version of every library node, with what each can reach and who uses it. */
export default function LibraryView({ onClose }: { onClose: () => void }) {
  const rows = useLibrary((s) => s.rows)
  const error = useLibrary((s) => s.error)
  const refresh = useLibrary((s) => s.refresh)
  useEffect(() => {
    void refresh()
  }, [refresh])

  const sorted = [...rows].sort((a, b) => a.name.localeCompare(b.name) || b.version - a.version)
  const onDeleted = async () => {
    await Promise.all([refresh(), useWorkflow.getState().loadRegistry()])
  }
  return (
    <div className="hid-overlay">
      <div className="hid-dialog pp-dialog" role="dialog" aria-modal="true" aria-label="Node library">
        <div className="hid-head">Node library</div>
        {error && <div className="sf-error">Failed to load the library: {error}</div>}
        {!rows.length && !error && <div className="insp-muted">No library nodes yet.</div>}
        {sorted.map((r) => (
          <Version key={r.type} row={r} onDeleted={onDeleted} />
        ))}
        <div className="hid-actions">
          <button type="button" className="pp-quiet" onClick={onClose}>
            Close
          </button>
        </div>
      </div>
    </div>
  )
}
