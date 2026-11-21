import type { WfEdge, WfNode, Workflow } from '../types'

/** Structural equality for JSON values; object key order does not matter. */
export function deepEqual(a: unknown, b: unknown): boolean {
  if (a === b) return true
  if (typeof a !== 'object' || typeof b !== 'object' || a === null || b === null) return false
  if (Array.isArray(a) !== Array.isArray(b)) return false
  if (Array.isArray(a)) {
    const bs = b as unknown[]
    return a.length === bs.length && a.every((v, i) => deepEqual(v, bs[i]))
  }
  const ao = a as Record<string, unknown>
  const bo = b as Record<string, unknown>
  const keys = Object.keys(ao).filter((k) => ao[k] !== undefined)
  const bKeys = Object.keys(bo).filter((k) => bo[k] !== undefined)
  return keys.length === bKeys.length && keys.every((k) => deepEqual(ao[k], bo[k]))
}

export function nodeChanged(a: WfNode, b: WfNode): boolean {
  return (
    !deepEqual(a.config, b.config) ||
    a.title !== b.title ||
    (a.notes ?? '') !== (b.notes ?? '') ||
    !deepEqual(a.agent ?? null, b.agent ?? null) ||
    !deepEqual(a.position, b.position)
  )
}

function edgeChanged(a: WfEdge, b: WfEdge): boolean {
  return a.back !== b.back
}

/**
 * Three-way merge by id: what the local side changed since `base` (edits, additions, removals)
 * wins; everything else follows `remote`.
 */
function mergeById<T extends { id: string }>(
  base: T[],
  local: T[],
  remote: T[],
  changed: (a: T, b: T) => boolean,
): T[] {
  const baseById = new Map(base.map((x) => [x.id, x]))
  const localById = new Map(local.map((x) => [x.id, x]))
  const remoteIds = new Set(remote.map((x) => x.id))
  // A local item is "ours" when local added it or changed it since base.
  const ours = (item: T) => {
    const b = baseById.get(item.id)
    return b === undefined || changed(b, item)
  }
  const out: T[] = []
  for (const r of remote) {
    const l = localById.get(r.id)
    if (l === undefined) {
      if (!baseById.has(r.id)) out.push(r) // added remotely
      continue // otherwise removed locally
    }
    out.push(ours(l) ? l : r)
  }
  for (const l of local) {
    if (!remoteIds.has(l.id) && ours(l)) out.push(l) // added locally, or kept by a local edit
  }
  return out
}

export function mergeWorkflows(base: Workflow, local: Workflow, remote: Workflow): Workflow {
  const nodes = mergeById(base.nodes, local.nodes, remote.nodes, nodeChanged)
  const present = new Set(nodes.map((n) => n.id))
  const edges = mergeById(base.edges, local.edges, remote.edges, edgeChanged).filter(
    (e) => present.has(e.source) && present.has(e.target),
  )
  return { ...remote, nodes, edges } // revision, name, settings: remote's
}
