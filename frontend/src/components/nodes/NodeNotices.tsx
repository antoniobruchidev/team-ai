import { useLibrary } from '../../store/library'
import { useWorkflow } from '../../store/workflow'
import type { NodeTypeInfo, WfNode } from '../../types'

/** Notices on a node card: unapproved code, an older library version, secrets not set. */
export default function NodeNotices({ node, info }: { node: WfNode; info: NodeTypeInfo | undefined }) {
  const waiting = useWorkflow((s) =>
    s.issues.some((i) => i.node_id === node.id && i.message.startsWith('code waits for')),
  )
  const library = info?.library
  const latest = useWorkflow((s) =>
    library ? Math.max(...s.registry.map((t) => (t.library?.name === library.name ? t.library.version : 0))) : 0,
  )
  const retype = useWorkflow((s) => s.retypeNode)
  const unset = useLibrary((s) =>
    s.rows.find((r) => r.type === node.type)?.secrets.filter((x) => !x.set).map((x) => x.name).join(' ') ?? '',
  )
  const notices = unset ? unset.split(' ') : []
  const older = library !== undefined && library !== null && latest > library.version
  if (!waiting && !older && !notices.length) return null
  return (
    <div className="hnode-notices">
      {waiting && <div className="hnode-notice">code waits for approval</div>}
      {library && older && (
        <div className="hnode-notice">
          <span>{`${library.registry_name ?? `v${library.version}`} (latest v${latest})`}</span>
          <button type="button" className="nodrag" onClick={() => retype(node.id, `lib:${library.name}@${latest}`)}>
            {`Use v${latest}`}
          </button>
        </div>
      )}
      {notices.map((name) => (
        <div key={name} className="hnode-notice">{`secret ${name} not set`}</div>
      ))}
    </div>
  )
}
