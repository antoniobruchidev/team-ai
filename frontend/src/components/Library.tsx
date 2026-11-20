import { useEffect, useMemo, useState } from 'react'
import { GROUP_TYPE } from '../store/flow'
import { useLibrary } from '../store/library'
import { useWorkflow } from '../store/workflow'
import type { NodeTypeInfo } from '../types'
import LibraryView from './LibraryView'

export const LIBRARY_SEARCH_ID = 'library-search'
export const NODE_DRAG_MIME = 'application/harness-node'

const UNSORTED = 'unsorted'
const labelOf = (t: NodeTypeInfo) => t.library!.registry_name ?? `${t.title} v${t.library!.version}`

const FAMILY_ORDER = ['goal', 'context', 'inference', 'classify', 'code', 'external', 'media', 'control', 'evaluate', 'library', 'output']

function familyRank(family: string): number {
  const i = FAMILY_ORDER.indexOf(family)
  return i === -1 ? FAMILY_ORDER.length : i
}

function Item({ t, label }: { t: NodeTypeInfo; label: string }) {
  return (
    <div
      className="library-item"
      draggable
      title={t.description}
      onDragStart={(e) => {
        e.dataTransfer.setData(NODE_DRAG_MIME, t.name)
        e.dataTransfer.effectAllowed = 'move'
      }}
    >
      <span
        className="library-swatch"
        style={{ background: typeof t.ui.color === 'string' ? t.ui.color : 'var(--mut)' }}
      />
      {label}
    </div>
  )
}

/**
 * Library nodes with a version in `matching`: the true latest version of each by name, its older
 * versions (newest first) beside it, whatever the search matched.
 */
function libraryEntries(matching: NodeTypeInfo[], all: NodeTypeInfo[]) {
  const names = new Set(matching.map((t) => t.library!.name))
  const byName = new Map<string, NodeTypeInfo[]>()
  for (const t of all) {
    if (t.library && names.has(t.library.name)) byName.set(t.library.name, [...(byName.get(t.library.name) ?? []), t])
  }
  return [...byName.values()]
    .map((all) => all.sort((a, b) => b.library!.version - a.library!.version))
    .sort((a, b) => a[0].title.localeCompare(b[0].title))
}

/** Entries grouped by registry family (by name, `unsorted` last), each family's by variant. */
function registryFamilies(entries: NodeTypeInfo[][]): [string, NodeTypeInfo[][]][] {
  const byFamily = new Map<string, NodeTypeInfo[][]>()
  for (const e of entries) {
    const family = e[0].library!.family ?? UNSORTED
    byFamily.set(family, [...(byFamily.get(family) ?? []), e])
  }
  const variant = (e: NodeTypeInfo[]) => e[0].library!.variant ?? ''
  for (const list of byFamily.values()) list.sort((a, b) => variant(a).localeCompare(variant(b)))
  return [...byFamily.entries()].sort(([a], [b]) => Number(a === UNSORTED) - Number(b === UNSORTED) || a.localeCompare(b))
}

export default function Library() {
  const registry = useWorkflow((s) => s.registry)
  const [query, setQuery] = useState('')
  const [viewOpen, setViewOpen] = useState(false)
  const refreshLibrary = useLibrary((s) => s.refresh)
  useEffect(() => {
    void refreshLibrary()
  }, [refreshLibrary])

  const groups = useMemo(() => {
    const q = query.trim().toLowerCase()
    const visible = registry.filter(
      (t) =>
        t.name !== 'goal' &&
        t.name !== 'operator' &&
        t.name !== GROUP_TYPE && // a box is only made with Group
        (!q || t.title.toLowerCase().includes(q) || t.name.toLowerCase().includes(q) ||
            (t.library?.registry_name ?? '').toLowerCase().includes(q)),
    )
    const byFamily = new Map<string, NodeTypeInfo[]>()
    for (const t of visible) byFamily.set(t.family, [...(byFamily.get(t.family) ?? []), t])
    return [...byFamily.entries()].sort(
      ([a], [b]) => familyRank(a) - familyRank(b) || a.localeCompare(b),
    )
  }, [registry, query])

  return (
    <div className="library">
      <input
        id={LIBRARY_SEARCH_ID}
        className="library-search"
        type="search"
        placeholder="Search nodes…"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      {groups.map(([family, types]) => (
        <div key={family} className="library-group">
          <div className="library-family">{family}</div>
          {family === 'library'
            ? registryFamilies(libraryEntries(types.filter((t) => t.library), registry)).map(([name, entries]) => (
                <div key={name}>
                  <div className="library-subfamily">{name}</div>
                  {entries.map(([latest, ...older]) => (
                    <div key={latest.library!.name}>
                      <Item t={latest} label={labelOf(latest)} />
                      {older.length > 0 && (
                        <details className="library-older">
                          <summary>{`Older versions of ${latest.title}`}</summary>
                          {older.map((t) => (
                            <Item key={t.name} t={t} label={labelOf(t)} />
                          ))}
                        </details>
                      )}
                    </div>
                  ))}
                </div>
              ))
            : types.map((t) => <Item key={t.name} t={t} label={t.title} />)}
        </div>
      ))}
      {groups.length === 0 && <div className="library-empty">No matching nodes</div>}
      <button type="button" className="library-open" onClick={() => setViewOpen(true)}>
        Library…
      </button>
      {viewOpen && <LibraryView onClose={() => setViewOpen(false)} />}
    </div>
  )
}
