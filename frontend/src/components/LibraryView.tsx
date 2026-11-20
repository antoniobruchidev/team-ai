import { useEffect, useMemo, useState } from 'react'
import { ApiError, api } from '../api/client'
import { useLibrary } from '../store/library'
import { useWorkflow } from '../store/workflow'
import type { LibraryRow } from '../types'
import { ReadOnlyCode, SideBySide } from './Proposals'

const message = (err: unknown) => (err instanceof Error ? err.message : String(err))
const UNSORTED = 'unsorted'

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

const label = (row: LibraryRow) => row.registry_name ?? `${row.title} v${row.version}`

/** One version on one line; Details opens what it can reach and who uses it. */
function Version({ row, onDeleted }: { row: LibraryRow; onDeleted: () => Promise<void> }) {
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [showCode, setShowCode] = useState(false)
  const [showDetails, setShowDetails] = useState(false)
  const used = row.used_by.length > 0
  const why = row.proposal?.case

  const remove = async () => {
    setBusy(true)
    setError(null)
    try {
      await api.deleteLibraryVersion(row.name, row.version)
      await onDeleted()
    } catch (err) {
      const refusal = err instanceof ApiError && err.status === 409
        ? (err.detail as { used_by?: string[]; pinned_by?: string[] } | null)
        : null
      const usedBy = refusal?.used_by
      const pinnedBy = refusal?.pinned_by
      setError(
        usedBy ? `in use by ${usedBy.join(', ')}` : pinnedBy ? `used inside ${pinnedBy.join(', ')}` : message(err),
      )
      if (usedBy) await onDeleted() // the list was stale
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="lv-version">
      <div className="lv-head">
        <button type="button" className="lv-line" aria-expanded={showDetails} onClick={() => setShowDetails(!showDetails)}>
          <span className="lv-title">{label(row)}</span>
          <span className="insp-muted">{row.title}</span>
        </button>
        <span className="chip">{row.effect}</span>
        <span className="insp-muted">{used ? `used by ${row.used_by.join(', ')}` : 'not used'}</span>
        <span className="lv-actions">
          <button type="button" className="pp-quiet" onClick={() => setShowCode(!showCode)}>
            {showCode ? 'Hide code' : 'Show code'}
          </button>
          <button type="button" className="pp-reject" disabled={used || busy} title={used ? 'In use' : undefined} onClick={remove}>
            Delete
          </button>
        </span>
      </div>
      {showDetails && (
        <>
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
        </>
      )}
      {showCode && (
        <div className="pp-code">
          <VersionCode row={row} />
        </div>
      )}
      {error && <div className="sf-error">{error}</div>}
    </div>
  )
}

type Variant = { variant: string; versions: LibraryRow[] } // newest first
type Family = { family: string; variants: Variant[] }

/** Library rows by registry family, then variant: families by name with unsorted last. */
export function groupRows(rows: LibraryRow[]): Family[] {
  const byFamily = new Map<string, Map<string, LibraryRow[]>>()
  for (const r of rows) {
    const family = r.family ?? UNSORTED
    const variant = r.family ? (r.variant ?? r.name) : r.name
    const variants = byFamily.get(family) ?? new Map<string, LibraryRow[]>()
    variants.set(variant, [...(variants.get(variant) ?? []), r])
    byFamily.set(family, variants)
  }
  return [...byFamily.entries()]
    .sort(([a], [b]) => Number(a === UNSORTED) - Number(b === UNSORTED) || a.localeCompare(b))
    .map(([family, variants]) => ({
      family,
      variants: [...variants.entries()]
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([variant, versions]) => ({ variant, versions: [...versions].sort((a, b) => b.version - a.version) })),
    }))
}

const matches = (row: LibraryRow, q: string) =>
  [row.registry_name, row.title, row.description, row.name].some((t) => t?.toLowerCase().includes(q))

/** Every library node by family and variant, collapsed until opened, with a search. */
export default function LibraryView({ onClose }: { onClose: () => void }) {
  const rows = useLibrary((s) => s.rows)
  const error = useLibrary((s) => s.error)
  const refresh = useLibrary((s) => s.refresh)
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState<Set<string>>(new Set())
  useEffect(() => {
    void refresh()
  }, [refresh])
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [onClose])

  const q = query.trim().toLowerCase()
  const families = useMemo(() => groupRows(q ? rows.filter((r) => matches(r, q)) : rows), [rows, q])
  const toggle = (family: string) =>
    setOpen((was) => {
      const next = new Set(was)
      if (next.has(family)) next.delete(family)
      else next.add(family)
      return next
    })
  const onDeleted = async () => {
    await Promise.all([refresh(), useWorkflow.getState().loadRegistry()])
  }

  return (
    <div className="hid-overlay">
      <div className="settings-window lv-window" role="dialog" aria-modal="true" aria-label="Node library">
        <div className="settings-head">
          <div className="hid-head">Node library</div>
          <button type="button" className="settings-close" aria-label="Close Node library" title="Close" onClick={onClose}>
            ✕
          </button>
        </div>
        <input
          className="library-search"
          type="search"
          placeholder="Search the library…"
          aria-label="Search the library"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <div className="lv-body">
          {error && <div className="sf-error">Failed to load the library: {error}</div>}
          {!rows.length && !error && <div className="insp-muted">No library nodes yet.</div>}
          {rows.length > 0 && !families.length && <div className="insp-muted">No matching nodes</div>}
          {families.map(({ family, variants }) => {
            const expanded = !!q || open.has(family)
            return (
              <div key={family} className="lv-family">
                <button type="button" className="lv-family-head" aria-expanded={expanded} onClick={() => toggle(family)}>
                  {`${expanded ? '▾' : '▸'} ${family}`}
                  <span className="insp-muted">{` ${variants.length} ${variants.length === 1 ? 'variant' : 'variants'}`}</span>
                </button>
                {expanded &&
                  variants.map(({ variant, versions: [latest, ...older] }) => (
                    <div key={variant} className="lv-variant">
                      <Version row={latest} onDeleted={onDeleted} />
                      {older.length > 0 && (
                        <details className="library-older">
                          <summary>{`Older versions (${older.length})`}</summary>
                          {older.map((r) => (
                            <Version key={r.type} row={r} onDeleted={onDeleted} />
                          ))}
                        </details>
                      )}
                    </div>
                  ))}
              </div>
            )
          })}
        </div>
      </div>
    </div>
  )
}
