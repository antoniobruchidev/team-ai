import { useEffect, useId, useMemo, useState } from 'react'
import { api, type BoxData } from '../api/client'
import { useOperator } from '../store/operator'
import { isLive, lastNodeRow, useRun } from '../store/run'
import { GROUP_TYPE, insideCount, isBox } from '../store/flow'
import { BOX_SEP, boxKey, boxName, useWorkflow, withoutAgents } from '../store/workflow'
import type { AgentProfile, LastRun, NodeHistoryEntry, NodeTypeInfo, PortInfo, WfNode } from '../types'
import { JsonField } from './fields'
import OutputView from './OutputView'
import { fmtClock, fmtCost, fmtDuration, shortId } from './runpanel/format'
import SaveToLibrary from './SaveToLibrary'
import SchemaForm from './SchemaForm'
import StorageSettings from './StorageSettings'
import SecretFields from './SecretFields'
import { ServiceDetails } from './ServiceDetails'

const TABS = ['Config', 'Last run', 'History', 'Notes'] as const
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

const fmtDateTime = (ts: number | null) => (ts == null ? '–' : new Date(ts * 1000).toLocaleString())

/** The node's latest finished execution from the server; refetched when it finishes in the live run. */
function LastRunView({ slug, nodeId }: { slug: string; nodeId: string }) {
  const [last, setLast] = useState<LastRun | null | undefined>(undefined)
  const [error, setError] = useState<string | null>(null)
  // Changes whenever the node finishes or fails an iteration, or a tool call to it returns.
  const finished = useRun((s) => {
    const n = s.nodes[nodeId]
    const settled = n && (n.status === 'done' || n.status === 'failed')
    const calls = s.toolCalls.filter((c) => c.toolNodeId === nodeId && c.done).length
    return `${settled ? `${n.iteration}:${n.status}` : ''}|${calls}`
  })
  const title = useWorkflow((s) => {
    const caller = last?.called_by
    return caller ? (s.workflow?.nodes.find((n) => n.id === caller)?.title || caller) : ''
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
  if (error) return <div className="sf-error">{error}</div>
  if (last === undefined) return <div className="insp-muted">loading…</div>
  if (last === null) return <div className="insp-muted">No runs yet</div>
  return (
    <div className="last-run">
      <div className="insp-muted">
        run #{shortId(last.run_id)} · iteration {last.iteration}
      </div>
      {last.called_by && <div className="lr-called">Called as a tool by {title}</div>}
      <div className="lr-meta">
        <span className={`pill pill-${last.status}`}>{last.status}</span>
        <span>started {fmtDateTime(last.started_at)}</span>
        <span>ended {fmtDateTime(last.finished_at)}</span>
      </div>
      {last.error && <div className="sf-error">{last.error}</div>}
      <div className="out-port-name">Inputs</div>
      <OutputView key={`${last.run_id}:${nodeId}:in`} runId={last.run_id} outputs={last.inputs ?? {}} />
      <div className="out-port-name">Outputs</div>
      <OutputView key={`${last.run_id}:${nodeId}:out`} runId={last.run_id} outputs={last.outputs ?? {}} />
      {last.logs.length > 0 && (
        <>
          <div className="out-port-name">Log</div>
          <div className="rp-log">
            {last.logs.map((l, i) => (
              <div key={i} className={`rp-logline lvl-${l.level}`}>
                <span className="rp-note">{fmtClock(l.ts)}</span>
                <span>{l.message}</span>
              </div>
            ))}
          </div>
        </>
      )}
      {last.tool_calls.length > 0 && (
        <>
          <div className="out-port-name">Tool calls</div>
          {last.tool_calls.map((c, i) => (
            <div key={i} className="lr-tool">
              <span className="rp-tool-name">{c.tool}</span> <span className="rp-note">{fmtClock(c.ts)}</span>
              {c.arguments && Object.keys(c.arguments).length > 0 && (
                <OutputView key={`${last.run_id}:${nodeId}:args${i}`} runId={last.run_id} outputs={c.arguments} />
              )}
              {c.error !== undefined ? (
                <div className="out-error">{c.error}</div>
              ) : (
                <OutputView key={`${last.run_id}:${nodeId}:tool${i}`} runId={last.run_id} outputs={c.outputs ?? {}} />
              )}
            </div>
          ))}
        </>
      )}
    </div>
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

const portList = (ports: PortInfo[] | undefined) => (ports ?? []).map((p) => `${p.name} (${p.type})`).join(', ') || 'none'

const AGENT_STEP_OWN = ['profile', 'output', 'schema']
const withoutProps = (schema: Record<string, unknown>, names: string[]) => ({
  ...schema,
  properties: Object.fromEntries(
    Object.entries((schema.properties ?? {}) as Record<string, unknown>).filter(([k]) => !names.includes(k)),
  ),
})

const AGENT_NEEDS_CLAUDE = 'Box agents need a Claude Code Operator.'
const INSTRUCTIONS_MAX = 4000 // the backend's BoxAgent limit

/** The box's agent: the profile it acts under (or none) and the owner's instructions. Saved with
 * the workflow like any node edit. */
function AgentSection({ node }: { node: WfNode }) {
  const id = useId()
  const setAgent = useWorkflow((s) => s.setAgent)
  const slug = useWorkflow((s) => s.workflow?.slug)
  const operatorAgent = useOperator((s) => s.status?.agent)
  const locked = useWorkflow((s) => s.openPath.length > 0) // edits do nothing while a box is open
  const [profiles, setProfiles] = useState<AgentProfile[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let cancelled = false
    api.agentProfiles().then(
      (p) => !cancelled && setProfiles(p),
      (err: unknown) => !cancelled && setError(err instanceof Error ? err.message : String(err)),
    )
    return () => {
      cancelled = true
    }
  }, [])
  useEffect(() => {
    // The Operator node's card polls the status; without one on screen, read it once.
    if (slug && !useOperator.getState().status) void useOperator.getState().load(slug)
  }, [slug])
  const agent = node.agent
  const names = (profiles ?? []).map((p) => p.name)
  if (agent && !names.includes(agent.profile)) names.push(agent.profile) // a profile gone since: still shown
  return (
    <div className="sf-field" role="group" aria-label="Agent">
      <div className="sf-label">Agent</div>
      <label className="sf-label" htmlFor={`${id}-profile`}>
        Profile
      </label>
      <select
        id={`${id}-profile`}
        className="sf-input"
        value={agent?.profile ?? ''}
        disabled={locked}
        onChange={(e) =>
          setAgent(node.id, e.target.value ? { profile: e.target.value, instructions: agent?.instructions ?? '' } : null)
        }
      >
        <option value="">No agent</option>
        {names.map((n) => (
          <option key={n} value={n}>
            {n}
          </option>
        ))}
      </select>
      <label className="sf-label" htmlFor={`${id}-instructions`}>
        Instructions
      </label>
      <textarea
        id={`${id}-instructions`}
        className="sf-input"
        maxLength={INSTRUCTIONS_MAX}
        disabled={!agent || locked}
        placeholder={agent ? 'What this box\'s agent should look after…' : 'Pick a profile first'}
        value={agent?.instructions ?? ''}
        onChange={(e) => agent && setAgent(node.id, { profile: agent.profile, instructions: e.target.value })}
      />
      <div className="insp-muted">{`${agent?.instructions.length ?? 0}/${INSTRUCTIONS_MAX}`}</div>
      {operatorAgent && operatorAgent !== 'claude_code' && <div className="insp-muted">{AGENT_NEEDS_CLAUDE}</div>}
      {error && <div className="sf-error">{error}</div>}
    </div>
  )
}

/** An agent step's own fields: the profile it runs under (a step names its own, inside a box or
 * not), the output kind, and the JSON Schema for a json output. The rest is the generic form. */
function AgentStepFields({ node }: { node: WfNode }) {
  const id = useId()
  const updateConfig = useWorkflow((s) => s.updateConfig)
  const [profiles, setProfiles] = useState<AgentProfile[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let cancelled = false
    api.agentProfiles().then(
      (p) => !cancelled && setProfiles(p),
      (err: unknown) => !cancelled && setError(err instanceof Error ? err.message : String(err)),
    )
    return () => {
      cancelled = true
    }
  }, [])
  const profile = typeof node.config.profile === 'string' ? node.config.profile : ''
  const output = node.config.output === 'json' ? 'json' : 'text'
  const names = (profiles ?? []).map((p) => p.name)
  if (profile && !names.includes(profile)) names.push(profile) // a profile gone since: still shown
  return (
    <div className="sf" role="group" aria-label="Agent step">
      <div className="sf-field">
        <label className="sf-label" htmlFor={`${id}-profile`}>
          Profile
        </label>
        <select
          id={`${id}-profile`}
          className="sf-input"
          value={profile}
          onChange={(e) => updateConfig(node.id, { profile: e.target.value })}
        >
          <option value="">none</option>
          {names.map((n) => (
            <option key={n} value={n}>
              {n}
            </option>
          ))}
        </select>
        {error && <div className="sf-error">{error}</div>}
      </div>
      <div className="sf-field">
        <label className="sf-label" htmlFor={`${id}-output`}>
          Output
        </label>
        <select
          id={`${id}-output`}
          className="sf-input"
          value={output}
          onChange={(e) => updateConfig(node.id, { output: e.target.value })}
        >
          <option value="text">text</option>
          <option value="json">json</option>
        </select>
      </div>
      {output === 'json' && (
        <div className="sf-field">
          <div className="sf-label">Schema</div>
          <JsonField id={`${id}-schema`} value={node.config.schema ?? null} nullable editor={false}
            onChange={(v) => updateConfig(node.id, { schema: v })} />
        </div>
      )}
    </div>
  )
}

/** A published box's registry name as the backend reads it, tagged with its saved agent's profile. */
function useRegistryName(node: WfNode, info: NodeTypeInfo | undefined): string {
  const slug = useWorkflow((s) => s.workflow?.slug ?? '')
  const revision = useWorkflow((s) => s.revision) // a saved agent change retags it
  const [box, setBox] = useState<BoxData | null>(null)
  const published = node.type !== GROUP_TYPE
  useEffect(() => {
    if (!published || !slug) return
    let cancelled = false
    api.box(slug, node.id).then(
      (b) => !cancelled && setBox({ ...b, node: node.id }),
      () => {}, // keep the registry's untagged name
    )
    return () => {
      cancelled = true
    }
  }, [published, slug, node.id, revision])
  if (!published) return 'not published'
  const mine = box?.node === node.id ? box : null // another box's name never shows while this one loads
  return mine?.registry_name ?? info?.library?.registry_name ?? node.type
}

/** A box on the canvas: what it is and what it holds, never its inner graph as a form. The inside
 * is for looking only, from Open. */
function BoxSummary({ node, info, ports }: { node: WfNode; info: NodeTypeInfo | undefined; ports: { inputs: PortInfo[]; outputs: PortInfo[] } | undefined }) {
  const openBox = useWorkflow((s) => s.openBox)
  const registryName = useRegistryName(node, info)
  return (
    <div className="sf" aria-label="Box summary">
      <div className="sf-field">
        <div className="sf-label">Box</div>
        <div>{node.title || info?.title || node.type}</div>
      </div>
      <div className="sf-field">
        <div className="sf-label">Registry</div>
        <div>{registryName}</div>
      </div>
      <div className="sf-field">
        <div>{`${insideCount(node, info)} inside`}</div>
      </div>
      <div className="sf-field">
        <div>{`Inputs: ${portList(ports?.inputs)}`}</div>
        <div>{`Outputs: ${portList(ports?.outputs)}`}</div>
      </div>
      <AgentSection node={node} />
      <div className="insp-muted">The inside is read-only: open the box to look at it.</div>
      <div className="insp-actions">
        <button onClick={() => void openBox(node.id)}>Open</button>
      </div>
    </div>
  )
}

/** The agent of a box inside the open box: shown, not edited here. When every open box is a group
 * the owner can remove it, saved through the groups' config; adding one is done on the canvas. */
function InnerAgent({ node, path }: { node: WfNode; path: string }) {
  const removeInnerAgent = useWorkflow((s) => s.removeInnerAgent)
  const throughGroups = useWorkflow((s) =>
    s.openPath.every((_, i) => s.openBoxes[boxKey(s.openPath.slice(0, i + 1))]?.type === GROUP_TYPE),
  )
  const agent = node.agent
  return (
    <div className="sf-field" role="group" aria-label="Agent">
      <div className="sf-label">Agent</div>
      {agent ? (
        <>
          <div className="sf-label">Profile</div>
          <div>{agent.profile}</div>
          <div className="sf-label">Instructions</div>
          <pre className="insp-ro-value">{agent.instructions || 'None'}</pre>
          {throughGroups && (
            <div className="insp-actions">
              <button onClick={() => removeInnerAgent(path)}>Remove agent</button>
            </div>
          )}
        </>
      ) : (
        <div className="insp-muted">No agent</div>
      )}
    </div>
  )
}

/** A config value as text: strings as they are, anything else as JSON. */
const shown = (v: unknown) => (typeof v === 'string' ? v : JSON.stringify(v, null, 2))

/** A node inside the open box, by its path id: looked at, never changed. Its runs and history are
 * the ones recorded under that path id. */
function InnerInspector() {
  const selectedId = useWorkflow((s) => s.selectedId)
  const key = useWorkflow((s) => boxKey(s.openPath))
  const box = useWorkflow((s) => s.openBoxes[key])
  const boxLabel = useWorkflow((s) => boxName(s.openPath[s.openPath.length - 1] ?? '', box))
  const prefix = key + BOX_SEP
  const node =
    selectedId?.startsWith(prefix) ? box?.graph.nodes.find((n) => prefix + n.id === selectedId) : undefined
  const info = useWorkflow((s) => s.registry.find((t) => t.name === node?.type))
  const slug = useWorkflow((s) => s.workflow?.slug ?? '')
  const [tab, setTab] = useState<Tab>('Config')
  if (!selectedId || !node) {
    return (
      <div className="inspector">
        <div className="insp-empty">Select a node</div>
      </div>
    )
  }
  const color = typeof info?.ui.color === 'string' ? info.ui.color : 'var(--mut)'
  const config = Object.entries(node.config)
  return (
    <div className="inspector">
      <div className="insp-head">
        <span className="insp-dot" style={{ background: color }} />
        <span className="insp-title insp-title-ro">{node.title || info?.title || node.id}</span>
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
        {tab === 'Config' && isBox(node, info) && <InnerAgent node={node} path={selectedId} />}
        {tab === 'Config' &&
          (config.length ? (
            <div className="sf">
              {config.map(([name, value]) => (
                <div key={name} className="sf-field">
                  <div className="sf-label">{name}</div>
                  <pre className="insp-ro-value">{shown(value)}</pre>
                </div>
              ))}
            </div>
          ) : (
            <div className="insp-muted">No settings</div>
          ))}
        {tab === 'Last run' && slug && <LastRunView key={selectedId} slug={slug} nodeId={selectedId} />}
        {tab === 'History' && slug && <History key={selectedId} slug={slug} nodeId={selectedId} />}
        {tab === 'Notes' && <div className="insp-muted insp-ro-notes">{node.notes || 'No notes'}</div>}
      </div>
      <div className="insp-foot">
        <span className="insp-muted">{`inside ${boxLabel} · read-only`}</span>
      </div>
    </div>
  )
}

export default function Inspector() {
  const boxOpen = useWorkflow((s) => s.openPath.length > 0)
  return boxOpen ? <InnerInspector /> : <CanvasInspector />
}

function CanvasInspector() {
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
  // Like the card's notice: the operator's code only its proposal may approve, never a library version.
  const codeWaits = useWorkflow((s) =>
    s.issues.some((i) => i.node_id === s.selectedId && i.message.startsWith('code waits for')),
  )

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
    updateConfig(copy, withoutAgents(node).config) // a copy carries no box agent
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
          (isBox(node, info) ? (
            <BoxSummary key={node.id} node={node} info={info} ports={livePorts ?? info} />
          ) : info ? (
            <>
              {node.type === 'agent_step' && <AgentStepFields key={`${node.id}-agent`} node={node} />}
              {node.type === 'storage' ? (
                <StorageSettings key={node.id} node={node} info={info} onChange={(patch) => updateConfig(node.id, patch)} />
              ) : (
                <SchemaForm
                  key={node.id}
                  schema={node.type === 'agent_step' ? withoutProps(info.config_schema, AGENT_STEP_OWN) : info.config_schema}
                  value={node.config}
                  widgets={widgets}
                  variables={variables}
                  onChange={(patch) => updateConfig(node.id, patch)}
                />
              )}
              {!!info.library?.secrets.length && <SecretFields key={node.id} names={info.library.secrets} />}
              {!info.library && !!info.secrets?.length && <SecretFields key={node.id} names={info.secrets} />}
              {!!info.services?.length && <ServiceDetails key={node.id} ids={info.services} locked={runLive} />}
            </>
          ) : (
            <div className="insp-muted">Unknown node type “{node.type}”</div>
          ))}
        {tab === 'Last run' && slug && <LastRunView key={node.id} slug={slug} nodeId={node.id} />}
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
            <button
              onClick={() => setSaving(true)}
              disabled={codeWaits}
              title="Publish this code as a reusable library node"
            >
              Save to library…
            </button>
          )}
          {node.type === 'python_code' && codeWaits && (
            <span className="insp-muted">Code waits for approval: approve its proposal first</span>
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
