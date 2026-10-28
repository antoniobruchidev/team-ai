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

function ToolCallRows({ runId, call }: { runId: string | undefined; call: ToolCall }) {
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
          {!call.done && <div className="rp-note">waiting…</div>}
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
  for (const [nodeId, n] of Object.entries(nodes)) {
    if (n.status !== 'running' && n.status !== 'waiting') continue
    if (!toolCalls.some((c) => c.llmId === nodeId && c.iteration === n.iteration)) continue
    rows.push({ nodeId, title: titleOf(nodeId), iteration: n.iteration, status: 'running', durationMs: 0 })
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
              <td>{r.status === 'running' ? '–' : fmtDuration(r.durationMs)}</td>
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
