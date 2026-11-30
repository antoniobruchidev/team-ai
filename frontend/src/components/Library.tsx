import { useEffect, useMemo, useState } from 'react'
import { GROUP_TYPE } from '../store/flow'
import { useLibrary } from '../store/library'
import { useWorkflow } from '../store/workflow'
import type { NodeTypeInfo } from '../types'
import LibraryView from './LibraryView'

export const LIBRARY_SEARCH_ID = 'library-search'
export const NODE_DRAG_MIME = 'application/harness-node'

const FAMILY_ORDER = ['goal', 'context', 'inference', 'classify', 'code', 'external', 'media', 'control', 'evaluate', 'output', 'agent', 'io']
const LIBRARY = 'library'

/** `abuse-report` reads `Abuse Report`. */
const readable = (slug: string) =>
  slug.split('-').filter(Boolean).map((w) => w[0].toUpperCase() + w.slice(1)).join(' ')

function familyRank(family: string): number {
  if (family === LIBRARY) return FAMILY_ORDER.length + 1 // the library comes last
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

interface Variant { slug: string; versions: NodeTypeInfo[] }
interface Family { slug: string; variants: Variant[] }

/**
 * The library nodes a search matched, as families of variants of versions (newest first). A match
 * on the family keeps all its variants; otherwise a variant stays when it, or one of its versions
 * (title, type key or bracket name), matches, with all its versions.
 */
function libraryTree(nodes: NodeTypeInfo[], q: string): Family[] {
  const families = new Map<string, Map<string, NodeTypeInfo[]>>()
  for (const t of nodes) {
    const family = t.library!.family ?? t.library!.name
    const variant = t.library!.variant ?? t.library!.name
    const variants = families.get(family) ?? new Map<string, NodeTypeInfo[]>()
    variants.set(variant, [...(variants.get(variant) ?? []), t])
    families.set(family, variants)
  }
  const named = (slug: string) => slug.toLowerCase().includes(q) || readable(slug).toLowerCase().includes(q)
  const has = (t: NodeTypeInfo) =>
    [t.title, t.name, t.library!.registry_name ?? ''].some((s) => s.toLowerCase().includes(q))
  return [...families.entries()]
    .map(([slug, variants]) => ({
      slug,
      variants: [...variants.entries()]
        .filter(([variant, versions]) => named(slug) || named(variant) || versions.some(has))
        .map(([variant, versions]) => ({
          slug: variant,
          versions: versions.sort((a, b) => b.library!.version - a.library!.version),
        }))
        .sort((a, b) => a.slug.localeCompare(b.slug)),
    }))
    .filter((f) => f.variants.length > 0)
    .sort((a, b) => a.slug.localeCompare(b.slug))
}

export default function Library() {
  const registry = useWorkflow((s) => s.registry)
  const [query, setQuery] = useState('')
  const [viewOpen, setViewOpen] = useState(false)
  const refreshLibrary = useLibrary((s) => s.refresh)
  useEffect(() => {
    void refreshLibrary()
  }, [refreshLibrary])

  const q = query.trim().toLowerCase()
  const { groups, libraryNodes, tree } = useMemo(() => {
    const byFamily = new Map<string, NodeTypeInfo[]>()
    for (const t of registry) {
      if (t.name === 'goal' || t.name === 'operator' || t.name === GROUP_TYPE) continue // a box is only made with Group
      if (t.family === LIBRARY) continue
      if (q && !t.title.toLowerCase().includes(q) && !t.name.toLowerCase().includes(q)) continue
      byFamily.set(t.family, [...(byFamily.get(t.family) ?? []), t])
    }
    const libraryNodes = registry.filter((t) => t.family === LIBRARY && t.library)
    return {
      groups: [...byFamily.entries()].sort(([a], [b]) => familyRank(a) - familyRank(b) || a.localeCompare(b)),
      libraryNodes,
      tree: q ? libraryTree(libraryNodes, q) : [],
    }
  }, [registry, q])
  const showLibrary = q ? tree.length > 0 : libraryNodes.length > 0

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
          {types.map((t) => <Item key={t.name} t={t} label={t.title} />)}
        </div>
      ))}
      {showLibrary && (
        <div className="library-group">
          <div className="library-family">{LIBRARY}</div>
          {!q && (
            <div className="library-empty">
              {`Type to search ${libraryNodes.length} library ${libraryNodes.length === 1 ? 'node' : 'nodes'}`}
            </div>
          )}
          {tree.map((family) => (
            <details key={family.slug} className="library-tree-family">
              <summary>{readable(family.slug)}</summary>
              {family.variants.map((variant) => (
                <details key={variant.slug} className="library-tree-variant">
                  <summary>{readable(variant.slug)}</summary>
                  {variant.versions.map((t) => (
                    <Item key={t.name} t={t} label={`v${t.library!.version}`} />
                  ))}
                </details>
              ))}
            </details>
          ))}
        </div>
      )}
      {groups.length === 0 && !showLibrary && <div className="library-empty">No matching nodes</div>}
      <button type="button" className="library-open" onClick={() => setViewOpen(true)}>
        Library…
      </button>
      {viewOpen && <LibraryView onClose={() => setViewOpen(false)} />}
    </div>
  )
}
