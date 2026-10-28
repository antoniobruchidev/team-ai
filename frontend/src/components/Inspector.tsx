import { useEffect, useMemo, useState } from 'react'
import { api } from '../api/client'
import { isLive, lastNodeRow, useRun } from '../store/run'
import { useWorkflow } from '../store/workflow'
import type { NodeHistoryEntry, NodeTypeInfo, WfNode } from '../types'
import OutputView from './OutputView'
import { fmtCost, fmtDuration, shortId } from './runpanel/format'
import SaveToLibrary from './SaveToLibrary'
import SchemaForm from './SchemaForm'
import SecretFields from './SecretFields'

const TABS = ['Config', 'Last output', 'History', 'Notes'] as const
type Tab = (typeof TABS)[number]

function TitleInput({ node, info }: { node: WfNode; info: NodeTypeInfo | undefined }) {
  const setTitle = useWorkflow((s) => s.setTitle)
  const [draft, setDraft] = useState(node.title)
  const commit = () => setTitle(node.id, draft.trim())
  return (
    <input
      className="insp-title"
      aria-label="Node title"
      value={draft}
      placeholder={info?.title ?? node.type}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === 'Enter') e.currentTarget.blur()
        if (e.key === 'Escape') {
          setDraft(node.title)
          e.currentTarget.blur()
        }
      }}
    />
  )
}

function LastOutput({ nodeId }: { nodeId: string }) {
  const runId = useRun((s) => s.run?.id)
  const byIter = useRun((s) => s.outputs[nodeId])
  const iterations = byIter ? Object.keys(byIter).map(Number) : []
  if (!runId || !iterations.length) return <div className="insp-muted">No output in the current run</div>
  const last = Math.max(...iterations)
  return (
    <>
      <div className="insp-muted">
        run #{shortId(runId)} · iteration {last}
      </div>
      <OutputView key={`${runId}:${nodeId}:${last}`} runId={runId} outputs={byIter[last]} />
    </>
  )
}

function History({ slug, nodeId }: { slug: string; nodeId: string }) {
  const [rows, setRows] = useState<NodeHistoryEntry[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let cancelled = false
    api
      .nodeHistory(slug, nodeId)
      .then((r) => !cancelled && setRows(r))
      .catch((err: unknown) => !cancelled && setError(err instanceof Error ? err.message : String(err)))
    return () => {
      cancelled = true
    }
  }, [slug, nodeId])
  if (error) return <div className="sf-error">{error}</div>
  if (!rows) return <div className="insp-muted">loading…</div>
  if (!rows.length) return <div className="insp-muted">This node has not run yet</div>
  return (
    <table className="rp-table">
      <thead>
        <tr>
          <th>Run</th>
          <th>Iter</th>
          <th>Status</th>
          <th>Duration</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={`${r.run_id}:${r.iteration}`} title={r.error ?? undefined}>
            <td>#{shortId(r.run_id)}</td>
            <td>{r.iteration}</td>
            <td>
              <span className={`pill pill-${r.status ?? 'unknown'}`}>{r.status ?? '–'}</span>
            </td>
            <td>
              {r.started_at != null && r.finished_at != null
                ? fmtDuration(Math.round((r.finished_at - r.started_at) * 1000))
                : '–'}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function FootStats({ nodeId }: { nodeId: string }) {
  const row = useRun((s) => lastNodeRow(s.timeline, nodeId))
  if (!row) return <span className="insp-muted">no runs yet</span>
  return (
    <span className="insp-muted">
      {fmtDuration(row.durationMs)} · {row.tokens ?? 0} tok · {fmtCost(row.cost)}
    </span>
  )
}

export default function Inspector() {
  const selectedId = useWorkflow((s) => s.selectedId)
  const node = useWorkflow((s) => s.workflow?.nodes.find((n) => n.id === s.selectedId))
  const info = useWorkflow((s) => s.registry.find((t) => t.name === node?.type))
  const livePorts = useWorkflow((s) => (s.selectedId ? s.portsByNode[s.selectedId] : undefined))
  const { updateConfig, setNotes, addNode, select } = useWorkflow.getState()
  const [tab, setTab] = useState<Tab>('Config')
  const slug = useWorkflow((s) => s.workflow?.slug ?? '')
  const lastRunId = useRun((s) => s.run?.id ?? s.runs[0]?.id ?? null)
  const runLive = useRun((s) => isLive(s.status))
  const [runError, setRunError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)

  const inputNames = (livePorts ?? info)?.inputs.map((p) => p.name).join('\n') ?? ''
  const variables = useMemo(() => [...new Set([...inputNames.split('\n').filter(Boolean), 'goal'])], [inputNames])

  if (!selectedId || !node) {
    return (
      <div className="inspector">
        <div className="insp-empty">Select a node</div>
      </div>
    )
  }

  const color = typeof info?.ui.color === 'string' ? info.ui.color : 'var(--mut)'
  const widgets = (info?.ui.widgets ?? {}) as Record<string, string>

  const duplicate = () => {
    const copy = addNode(node.type, { x: node.position.x + 40, y: node.position.y + 40 })
    updateConfig(copy, structuredClone(node.config))
    select(copy)
  }

  const runThisNode = async () => {
    if (!lastRunId) return
    setRunError(null)
    try {
      if (useWorkflow.getState().dirty) await useWorkflow.getState().save()
      await useRun.getState().start(slug, {
        from_node: node.id,
        parent_run_id: lastRunId,
        continue_downstream: false,
      })
    } catch (err) {
      setRunError(err instanceof Error ? err.message : String(err))
    }
  }

  return (
    <div className="inspector">
      <div className="insp-head">
        <span className="insp-dot" style={{ background: color }} />
        <TitleInput key={node.id} node={node} info={info} />
        <span className="chip">{node.type}</span>
      </div>
      <div className="insp-tabs" role="tablist">
        {TABS.map((t) => (
          <button key={t} role="tab" aria-selected={tab === t} className={tab === t ? 'insp-tab active' : 'insp-tab'} onClick={() => setTab(t)}>
            {t}
          </button>
        ))}
      </div>
      <div className="insp-body">
        {tab === 'Config' &&
          (info ? (
            <>
              <SchemaForm
                key={node.id}
                schema={info.config_schema}
                value={node.config}
                widgets={widgets}
                variables={variables}
                onChange={(patch) => updateConfig(node.id, patch)}
              />
              {!!info.library?.secrets.length && <SecretFields key={node.id} names={info.library.secrets} />}
            </>
          ) : (
            <div className="insp-muted">Unknown node type “{node.type}”</div>
          ))}
        {tab === 'Last output' && <LastOutput nodeId={node.id} />}
        {tab === 'History' && slug && <History key={node.id} slug={slug} nodeId={node.id} />}
        {tab === 'Notes' && (
          <textarea
            key={node.id}
            className="sf-input insp-notes"
            aria-label="Notes"
            placeholder="Notes about this node…"
            value={node.notes ?? ''}
            onChange={(e) => setNotes(node.id, e.target.value)}
          />
        )}
      </div>
      <div className="insp-foot">
        {runError ? (
          <span className="sf-error" title={runError}>
            {runError}
          </span>
        ) : (
          <FootStats nodeId={node.id} />
        )}
        <div className="insp-actions">
          <button
            onClick={runThisNode}
            disabled={!lastRunId || runLive}
            title={lastRunId ? 'Re-run this node with inputs from the last run' : 'Run the workflow once first'}
          >
            Run this node
          </button>
          {node.type === 'python_code' && (
            <button onClick={() => setSaving(true)} title="Publish this code as a reusable library node">
              Save to library…
            </button>
          )}
          <button onClick={duplicate} disabled={node.type === 'goal' || node.type === 'operator'}>
            Duplicate
          </button>
        </div>
      </div>
      {saving && <SaveToLibrary node={node} onClose={() => setSaving(false)} />}
    </div>
  )
}
