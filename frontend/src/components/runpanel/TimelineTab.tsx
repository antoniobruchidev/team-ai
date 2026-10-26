import { isLive, useRun } from '../../store/run'
import { PortValue } from '../OutputView'
import { useWorkflow } from '../../store/workflow'
import { fmtCost, fmtDuration } from './format'

function useColorFor() {
  const workflow = useWorkflow((s) => s.workflow)
  const registry = useWorkflow((s) => s.registry)
  return (nodeId: string) => {
    const type = workflow?.nodes.find((n) => n.id === nodeId)?.type
    const c = registry.find((t) => t.name === type)?.ui.color
    return typeof c === 'string' ? c : 'var(--mut)'
  }
}

export default function TimelineTab() {
  const timeline = useRun((s) => s.timeline)
  const run = useRun((s) => s.run)
  const status = useRun((s) => s.status)
  const colorFor = useColorFor()
  const result = run && !isLive(status) ? (run.goal_result ?? null) : null
  const resultBlock = run && result !== null && (
    <div className="rp-result-block">
      <div className="out-port-name">Result</div>
      <PortValue key={run.id} runId={run.id} value={result} />
    </div>
  )
  if (!timeline.length) {
    return (
      <>
        {resultBlock}
        <div className="rp-empty">No nodes finished yet</div>
      </>
    )
  }
  return (
    <>
      {resultBlock}
      <table className="rp-table">
        <thead>
          <tr>
            <th>Node</th>
            <th>Iter</th>
            <th>Status</th>
            <th>Duration</th>
            <th>Cost</th>
          </tr>
        </thead>
        <tbody>
          {timeline.map((r, i) => (
            <tr key={i} title={r.note}>
              <td>
                <span className="rp-dot" style={{ background: colorFor(r.nodeId) }} />
                {r.title}
              </td>
              <td>{r.iteration}</td>
              <td>
                <span className={`pill pill-${r.status}`}>{r.status}</span>
                {r.note && r.status === 'done' && <span className="rp-note"> {r.note}</span>}
              </td>
              <td>{fmtDuration(r.durationMs)}</td>
              <td>{r.cost !== undefined ? fmtCost(r.cost) : '–'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  )
}
