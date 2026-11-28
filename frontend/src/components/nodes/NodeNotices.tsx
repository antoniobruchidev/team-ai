import { useEffect, useState } from 'react'
import { api } from '../../api/client'
import { GROUP_TYPE, isBox } from '../../store/flow'
import { useLibrary } from '../../store/library'
import { useRun } from '../../store/run'
import { useWorkflow } from '../../store/workflow'
import type { InnerGraph, NodeTypeInfo, WfNode } from '../../types'

const PINNED = /^lib:(.+)@(\d+)$/
const MAX_DEPTH = 16 // boxes nest; a box never contains itself, so this only stops a broken graph

/** Every library type pinned inside a graph, at any depth: through nested groups, and through the
 * graphs nested master nodes pin (read from their library versions). */
async function pinnedInside(graph: InnerGraph | undefined, registry: NodeTypeInfo[], depth = 0): Promise<string[]> {
  if (!graph || !Array.isArray(graph.nodes) || depth > MAX_DEPTH) return []
  const found: string[] = []
  for (const n of graph.nodes) {
    if (n.type === GROUP_TYPE) {
      found.push(...(await pinnedInside(n.config as unknown as InnerGraph, registry, depth + 1)))
      continue
    }
    if (!PINNED.test(n.type)) continue
    found.push(n.type)
    const lib = registry.find((t) => t.name === n.type)?.library
    if (lib?.master) found.push(...(await pinnedInside(await masterGraph(lib.name, lib.version), registry, depth + 1)))
  }
  return found
}

// A library version never changes, so its graph is read once; a failed read is not kept.
const masterGraphs = new Map<string, Promise<InnerGraph | undefined>>()

/** Forgets the graphs read so far (tests). */
export function clearMasterGraphs(): void {
  masterGraphs.clear()
}

function masterGraph(name: string, version: number): Promise<InnerGraph | undefined> {
  const key = `${name}@${version}`
  let found = masterGraphs.get(key)
  if (!found) {
    found = api.libraryVersion(name, version).then((full) => (full.spec as unknown as { graph?: InnerGraph }).graph)
    masterGraphs.set(key, found)
    found.catch(() => masterGraphs.delete(key))
  }
  return found
}

/** The library types pinned inside a box (none for any other node). */
function usePinnedInside(node: WfNode, info: NodeTypeInfo | undefined): string[] {
  const registry = useWorkflow((s) => s.registry)
  const box = isBox(node, info)
  const lib = info?.library
  const [pinned, setPinned] = useState<string[]>([])
  useEffect(() => {
    if (!box) return
    let live = true
    const graph =
      node.type === GROUP_TYPE
        ? Promise.resolve(node.config as unknown as InnerGraph)
        : lib
          ? masterGraph(lib.name, lib.version)
          : Promise.resolve(undefined)
    graph.then((g) => pinnedInside(g, registry)).then(
      (types) => live && setPinned(types),
      () => live && setPinned([]), // unreadable: no notice
    )
    return () => {
      live = false
    }
  }, [box, node.type, node.config, lib?.name, lib?.version, registry])
  return box ? pinned : []
}

/** Whole minutes left until an ISO stop time, at least 1 while it is still ahead. */
function minutesLeft(stopAt: string): number {
  return Math.max(1, Math.ceil((Date.parse(stopAt) - Date.now()) / 60000))
}

/** A serving node's lines: where it answers, connections from outside (with an exposed port), when it stops, and a Stop button. */
function ServingNotice({ nodeId, readOnly }: { nodeId: string; readOnly: boolean }) {
  const node = useRun((s) => s.nodes[nodeId])
  const runId = useRun((s) => s.run?.id)
  const [error, setError] = useState<string | null>(null)
  const [stopping, setStopping] = useState(false)
  const serving = node?.status === 'serving'
  useEffect(() => {
    if (!serving) setStopping(false) // service_stopped arrived: a later serve starts fresh
  }, [serving])
  if (node?.status !== 'serving') return null
  // A Docker service names its first port twice (as `address` and by its port): list each once.
  const addresses = [...new Set(Object.values(node.addresses ?? {}))]
  return (
    <div className="hnode-notices">
      <div className="hnode-notice">{`serving${addresses.length ? ` · ${addresses.join(' ')}` : ''}`}</div>
      {(node.exposed?.length ?? 0) > 0 && (
        <div className="hnode-notice">{`${node.requests ?? 0} ${(node.requests ?? 0) === 1 ? 'connection' : 'connections'} from outside`}</div>
      )}
      {node.stopAt && !Number.isNaN(Date.parse(node.stopAt)) && (
        <div className="hnode-notice">{`stops in ${minutesLeft(node.stopAt)} min`}</div>
      )}
      {!readOnly && runId && (
        <div className="hnode-notice">
          <button
            type="button"
            className="nodrag"
            onClick={() => {
              setStopping(true)
              api
                .stopService(runId, nodeId)
                .then(() => setError(null))
                .catch((e: unknown) => {
                  setStopping(false)
                  setError(e instanceof Error ? e.message : String(e))
                })
            }}
            disabled={stopping}
          >
            {stopping ? 'stopping…' : 'Stop service'}
          </button>
        </div>
      )}
      {error && <div className="hnode-notice">{error}</div>}
    </div>
  )
}

/** Notices on a node card: unapproved code, an older library version, newer versions inside a box,
 * secrets not set. */
export default function NodeNotices({
  node,
  info,
  readOnly = false,
}: {
  node: WfNode
  info: NodeTypeInfo | undefined
  /** Inside an open box: the notices show, without the button that would change the node. */
  readOnly?: boolean
}) {
  const waiting = useWorkflow((s) =>
    s.issues.some((i) => i.node_id === node.id && i.message.startsWith('code waits for')),
  )
  const library = info?.library
  const latest = useWorkflow((s) =>
    library ? Math.max(...s.registry.map((t) => (t.library?.name === library.name ? t.library.version : 0))) : 0,
  )
  const pinned = usePinnedInside(node, info)
  const newerInside = useWorkflow((s) =>
    pinned.some((type) => {
      const [, name, version] = PINNED.exec(type)!
      return s.registry.some((t) => t.library?.name === name && t.library.version > Number(version))
    }),
  )
  const retype = useWorkflow((s) => s.retypeNode)
  const unset = useLibrary((s) =>
    s.rows.find((r) => r.type === node.type)?.secrets.filter((x) => !x.set).map((x) => x.name).join(' ') ?? '',
  )
  const notices = unset ? unset.split(' ') : []
  const older = library !== undefined && library !== null && latest > library.version
  const serving = <ServingNotice nodeId={node.id} readOnly={readOnly} />
  if (!waiting && !older && !newerInside && !notices.length) return serving
  return (
    <>
    {serving}
    <div className="hnode-notices">
      {waiting && <div className="hnode-notice">code waits for approval</div>}
      {library && older && (
        <div className="hnode-notice">
          <span>{`${library.registry_name ?? `v${library.version}`} (latest v${latest})`}</span>
          {!readOnly && (
            <button type="button" className="nodrag" onClick={() => retype(node.id, `lib:${library.name}@${latest}`)}>
              {`Use v${latest}`}
            </button>
          )}
        </div>
      )}
      {newerInside && <div className="hnode-notice">newer inside</div>}
      {notices.map((name) => (
        <div key={name} className="hnode-notice">{`secret ${name} not set`}</div>
      ))}
    </div>
    </>
  )
}
