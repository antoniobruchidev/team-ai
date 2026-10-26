import { useState } from 'react'
import { isLive, useRun } from '../store/run'
import { useWorkflow } from '../store/workflow'
import CostTab from './runpanel/CostTab'
import { fmtCost, isBlob, pretty, shortId } from './runpanel/format'
import LogTab from './runpanel/LogTab'
import OutputsTab from './runpanel/OutputsTab'
import TimelineTab from './runpanel/TimelineTab'

const TABS = ['Timeline', 'Log', 'Outputs', 'Cost'] as const
type Tab = (typeof TABS)[number]

/** One-line preview of a goal result; a blob reference shows its stored preview. */
function resultText(v: unknown): string {
  const text = isBlob(v) ? `${v.preview ?? ''}…` : pretty(v)
  return text.replace(/\s+/g, ' ').trim()
}

export default function RunPanel() {
  const [tab, setTab] = useState<Tab>('Timeline')
  const [collapsed, setCollapsed] = useState(false)
  const runId = useRun((s) => s.run?.id)
  const status = useRun((s) => s.status)
  const cost = useRun((s) => s.cost)
  const result = useRun((s) => (s.run && !isLive(s.status) ? (s.run.goal_result ?? null) : null))

  const apply = useRun((s) => s.apply)
  const canApply = useRun((s) => isLive(s.status) && !!s.run)
  const snapshotRev = useRun((s) => s.run?.workflow_snapshot?.revision ?? 0)
  const revision = useWorkflow((s) => s.revision)
  const stale = canApply && revision > snapshotRev

  const summary = runId ? `run #${shortId(runId)} · ${status ?? '…'} · ${fmtCost(cost)}` : 'no run yet'
  const chevron = (
    <button
      type="button"
      className="rp-chevron"
      aria-label={collapsed ? 'Expand run panel' : 'Collapse run panel'}
      aria-expanded={!collapsed}
      onClick={() => setCollapsed((c) => !c)}
    >
      {collapsed ? '▴' : '▾'}
    </button>
  )

  if (collapsed) {
    return (
      <div className="runpanel collapsed">
        {result !== null && (
          <span className="rp-result" title={resultText(result)}>
            Result: {resultText(result)}
          </span>
        )}
        <span className="rp-summary">{summary}</span>
        {chevron}
      </div>
    )
  }

  return (
    <div className="runpanel">
      <div className="rp-head">
        <div className="rp-tabs" role="tablist">
          {TABS.map((t) => (
            <button
              key={t}
              role="tab"
              aria-selected={tab === t}
              className={tab === t ? 'rp-tab active' : 'rp-tab'}
              onClick={() => setTab(t)}
            >
              {t}
            </button>
          ))}
        </div>
        <button
          type="button"
          className="rp-apply"
          disabled={!stale}
          onClick={() => void apply()}
        >
          Apply current graph to this run
        </button>
        <span className="rp-summary">{summary}</span>
        {chevron}
      </div>
      <div className="rp-body">
        {tab === 'Timeline' && <TimelineTab />}
        {tab === 'Log' && <LogTab />}
        {tab === 'Outputs' && <OutputsTab />}
        {tab === 'Cost' && <CostTab />}
      </div>
    </div>
  )
}
