import { useRun } from '../../store/run'
import { useWorkflow } from '../../store/workflow'
import OutputView from '../OutputView'

export default function OutputsTab() {
  const selectedId = useWorkflow((s) => s.selectedId)
  const runId = useRun((s) => s.run?.id)
  const byIter = useRun((s) => (selectedId ? s.outputs[selectedId] : undefined))
  if (!selectedId) return <div className="rp-empty">Select a node to see its outputs</div>
  if (!runId || !byIter) return <div className="rp-empty">No outputs for this node in this run</div>
  const iterations = Object.keys(byIter).map(Number).sort((a, b) => a - b)
  return (
    <div className="rp-outputs">
      {iterations.map((it) => (
        <div key={`${runId}:${selectedId}:${it}`} className="rp-iter">
          <div className="rp-iter-head">iteration {it}</div>
          <OutputView runId={runId} outputs={byIter[it]} />
        </div>
      ))}
    </div>
  )
}
