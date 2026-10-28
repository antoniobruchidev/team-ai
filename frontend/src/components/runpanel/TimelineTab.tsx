import { isLive, useRun, type TimelineRow, type ToolCall } from '../../store/run'
import OutputView, { PortValue } from '../OutputView'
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

const isRecord = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v)
const isEmptyRecord = (v: unknown) => isRecord(v) && Object.keys(v).length === 0

function ToolCallRows({ runId, call, stopped }: { runId: string | undefined; call: ToolCall; stopped: boolean }) {
  const args = call.arguments === undefined || isEmptyRecord(call.arguments) ? '' : pretty(call.arguments)
  return (
    <>
      <tr className="rp-tool-row">
        <td colSpan={5}>
          <span className="rp-tool-name">{call.tool}</span>
          {call.toolNodeId && <span className="rp-note"> ({call.toolNodeId})</span>}
          {args && isRecord(call.arguments) ? (
            runId ? <OutputView runId={runId} outputs={call.arguments} /> : <pre className="out-pre">{args}</pre>
          ) : (
            args && <pre className="out-pre">{args}</pre>
          )}
          {!call.done && <div className="rp-note">{stopped ? 'stopped' : 'waiting…'}</div>}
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
  const nodes = useRun((s) => s.nodes)
  const workflow = useWorkflow((s) => s.workflow)
  const registry = useWorkflow((s) => s.registry)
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
  // A step still running shows as a provisional row so its tool calls are visible while it waits
  // on them; once it finishes, its real row replaces this one and the calls stay under it.
  const titleOf = (id: string) => {
    const n = workflow?.nodes.find((x) => x.id === id)
    return n?.title || registry.find((t) => t.name === n?.type)?.title || id
  }
  const rows: TimelineRow[] = [...timeline]
  const isLiveStep = (nodeId: string, iteration: number) => {
    const n = nodes[nodeId]
    return !!n && n.iteration === iteration && (n.status === 'running' || n.status === 'waiting')
  }
  // A step with calls but no finished row is still running, or the run ended under it (stopped).
  const seen = new Set(timeline.filter((r) => r.kind !== 'note').map((r) => `${r.nodeId}:${r.iteration}`))
  for (const c of toolCalls) {
    const key = `${c.llmId}:${c.iteration}`
    if (seen.has(key)) continue
    seen.add(key)
    const status = isLiveStep(c.llmId, c.iteration) ? 'running' : 'stopped'
    rows.push({ nodeId: c.llmId, title: titleOf(c.llmId), iteration: c.iteration, status, durationMs: 0 })
  }
  if (!rows.length) {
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
          {rows.map((r, i) => [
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
              <td>{r.status === 'running' || r.status === 'stopped' ? '–' : fmtDuration(r.durationMs)}</td>
              <td>{r.cost !== undefined ? fmtCost(r.cost) : '–'}</td>
            </tr>,
            ...(r.kind === 'note'
              ? []
              : toolCalls
                  .filter((c) => c.llmId === r.nodeId && c.iteration === r.iteration)
                  .map((c, j) => <ToolCallRows key={`${i}:${j}`} runId={run?.id} call={c} stopped={r.status === 'stopped'} />)),
          ])}
        </tbody>
      </table>
    </>
  )
}
