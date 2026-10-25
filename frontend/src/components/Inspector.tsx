import { useMemo, useState } from 'react'
import { useWorkflow } from '../store/workflow'
import type { NodeTypeInfo, WfNode } from '../types'
import SchemaForm from './SchemaForm'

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

export default function Inspector() {
  const selectedId = useWorkflow((s) => s.selectedId)
  const node = useWorkflow((s) => s.workflow?.nodes.find((n) => n.id === s.selectedId))
  const info = useWorkflow((s) => s.registry.find((t) => t.name === node?.type))
  const livePorts = useWorkflow((s) => (s.selectedId ? s.portsByNode[s.selectedId] : undefined))
  const { updateConfig, setNotes, addNode, select } = useWorkflow.getState()
  const [tab, setTab] = useState<Tab>('Config')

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
            <SchemaForm
              key={node.id}
              schema={info.config_schema}
              value={node.config}
              widgets={widgets}
              variables={variables}
              onChange={(patch) => updateConfig(node.id, patch)}
            />
          ) : (
            <div className="insp-muted">Unknown node type “{node.type}”</div>
          ))}
        {(tab === 'Last output' || tab === 'History') && <div className="insp-muted">Available after a run</div>}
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
        <span className="insp-muted">no runs yet</span>
        <div className="insp-actions">
          <button disabled title="Available once runs are wired up">
            Run this node
          </button>
          <button onClick={duplicate} disabled={node.type === 'goal'}>
            Duplicate
          </button>
        </div>
      </div>
    </div>
  )
}
