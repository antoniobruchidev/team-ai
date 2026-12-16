// The TV's last run panel: beside the focused node, its last run's inputs and outputs, view-only.
import { useEffect, useState } from 'react'
import { api } from '../api/client'
import OutputView from '../components/OutputView'
import { useRun } from '../store/run'
import { useWorkflow } from '../store/workflow'
import type { LastRun } from '../types'

/** `nodeId`'s last run from the TV's data (`tvData`), read again whenever the node settles in the live run.
 * No logs, no tool calls, no history: what reads from a sofa. */
export default function TvLastRun({ nodeId }: { nodeId: string }) {
  const slug = useWorkflow((s) => s.workflow?.slug ?? '')
  const [last, setLast] = useState<LastRun | null | undefined>(undefined)
  const [error, setError] = useState<string | null>(null)
  // As the inspector's last run: changes whenever the node finishes or fails an iteration, or a tool call to it returns.
  const finished = useRun((s) => {
    const n = s.nodes[nodeId]
    const settled = n && (n.status === 'done' || n.status === 'failed')
    const calls = s.toolCalls.filter((c) => c.toolNodeId === nodeId && c.done).length
    return `${settled ? `${n.iteration}:${n.status}` : ''}|${calls}`
  })
  useEffect(() => {
    let cancelled = false
    api
      .nodeLastRun(slug, nodeId)
      .then((r) => {
        if (cancelled) return
        setLast(r)
        setError(null)
      })
      .catch((err: unknown) => !cancelled && setError(err instanceof Error ? err.message : String(err)))
    return () => {
      cancelled = true
    }
  }, [slug, nodeId, finished])
  if (error) return <div className="tv-lr-muted">{error}</div>
  if (last === undefined) return <div className="tv-lr-muted">loading…</div>
  if (last === null) return <div className="tv-lr-muted">No runs yet</div>
  return (
    <div className="tv-lr-body">
      <span className={`pill pill-${last.status}`}>{last.status}</span>
      {last.error && <div className="tv-lr-error">{last.error}</div>}
      <div className="out-port-name">Inputs</div>
      <OutputView key={`${last.run_id}:${nodeId}:in`} runId={last.run_id} outputs={last.inputs ?? {}} />
      <div className="out-port-name">Outputs</div>
      <OutputView key={`${last.run_id}:${nodeId}:out`} runId={last.run_id} outputs={last.outputs ?? {}} />
    </div>
  )
}
