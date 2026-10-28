import { isLive, useRun, type ToolCall } from '../../store/run'
import { PortValue } from '../OutputView'
import { useWorkflow } from '../../store/workflow'
import { fmtClock, fmtCost, fmtDuration, pretty } from './format'

function useColorFor() {
  const workflow = useWorkflow((s) => s.workflow)
  const registry = useWorkflow((s) => s.registry)
  return (nodeId: string) => {
    const type = workflow?.nodes.find((n) => n.id === nodeId)?.type
    const c = registry.find((t) => t.name === type)?.ui.color
    return typeof c === 'string' ? c : 'var(--mut)'
  }
}

function ToolCallRows({ runId, call }: { runId: string | undefined; call: ToolCall }) {
  const args = call.arguments === undefined ? '' : pretty(call.arguments)
  return (
    <>
      <tr className="rp-tool-row">
        <td colSpan={5}>
          <span className="rp-tool-name">{call.tool}</span>
          {call.toolNodeId && <span className="rp-note"> ({call.toolNodeId})</span>}
          {args && <pre className="out-pre">{args}</pre>}
          {!call.done && <div className="rp-note">running…</div>}
          {call.error !== undefined && <div className="out-error">{call.error}</div>}
          {call.outputs &&
            Object.entries(call.outputs).map(([port, value]) => (
              <div key={port} className="out-port">
                <div className="out-port-name">{port}</div>
                {runId ? <PortValue runId={runId} value={value} /> : <pre className="out-pre">{pretty(value)}</pre>}
              </div>
            ))}
        </td>
      </tr>
      {call.notes.map((n, i) => (
        <tr key={i} className="rp-tool-row rp-tool-note">
          <td colSpan={5}>
            <span className="rp-note">{fmtClock(n.ts)}</span> {n.text}
          </td>
        </tr>
      ))}
    </>
  )
}

export default function TimelineTab() {
  const toolCalls = useRun((s) => s.toolCalls)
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
          {timeline.map((r, i) => [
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
            </tr>,
            ...(r.kind === 'note'
              ? []
              : toolCalls
                  .filter((c) => c.llmId === r.nodeId && c.iteration === r.iteration)
                  .map((c, j) => <ToolCallRows key={`${i}:${j}`} runId={run?.id} call={c} />)),
          ])}
        </tbody>
      </table>
    </>
  )
}
