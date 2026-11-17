import { useEffect, useState } from 'react'
import { AGENT_LABEL, DEFAULT_CAP_USD, DISCONNECTED_NOTE, KEY_NOTE, modeLimit, useOperator } from '../../store/operator'
import { useRun } from '../../store/run'
import { useWorkflow } from '../../store/workflow'
import { useModels } from '../../store/models'
import { api } from '../../api/client'
import { ModelDetails } from '../ModelDetails'
import type { OperatorAgent, OperatorMode, PortInfo } from '../../types'

const CAP_INVALID_NOTE = 'Enter a number of dollars, 0 or more; leave it empty for no cap.'
const MODES: OperatorMode[] = ['edit', 'monitor']
const MODE_NOTE: Record<OperatorMode, string> = {
  edit: 'Operator may change and run the graph.',
  monitor: 'Operator may only watch and report.',
}

/** Operator-specific controls shown inside the node card. */
export default function OperatorBody({ outputs }: { outputs: PortInfo[] }) {
  const slug = useWorkflow((s) => s.workflow?.slug)
  const status = useOperator((s) => s.status)
  const error = useOperator((s) => s.error)
  const { load, start, stop, setMode, setAgent, acknowledge, startPolling, stopPolling, togglePane } = useOperator.getState()
  const openWakes = useRun((s) => s.openWakes)
  const emit = useRun((s) => s.emit)
  const done = useRun((s) => s.done)
  const catalog = useModels((s) => s.data) // a Settings save changes the suggestions
  const [acking, setAcking] = useState(false)
  const [drafts, setDrafts] = useState<Record<string, string>>({})
  const [modelDraft, setModelDraft] = useState<string | null>(null)
  const [capDraft, setCapDraft] = useState<string | null>(null)
  const [capInvalid, setCapInvalid] = useState(false)
  const [suggestions, setSuggestions] = useState<string[]>([])
  const agent = status?.agent ?? 'claude_code'
  const savedModel = status?.model ?? ''
  // Every save sends the current cap: the backend resets an omitted one to its default. null is a cleared cap.
  const savedCap = status?.cap_usd === undefined ? DEFAULT_CAP_USD : status.cap_usd

  useEffect(() => {
    if (!slug) return
    void load(slug)
    startPolling(slug)
    return stopPolling
  }, [slug, load, startPolling, stopPolling])

  useEffect(() => {
    if (agent !== 'opencode') return
    api.operatorModels().then(setSuggestions, () => {})
  }, [agent, catalog])

  if (!slug) return null
  const state = status?.state ?? 'stopped'
  const mode = status?.mode ?? 'edit'
  const running = state !== 'stopped'
  // Keep React Flow from treating clicks and keystrokes in the body as canvas gestures.
  const stop_ = (e: React.SyntheticEvent) => e.stopPropagation()
  const saveModel = async () => {
    if (modelDraft === null || modelDraft === savedModel) return
    if (await setAgent(slug, agent, modelDraft, savedCap)) setModelDraft(null)
  }
  const saveCap = async (el: HTMLInputElement) => {
    if (capDraft === null) return
    // A number input reports '' for text it cannot parse: that is a bad value, not a cleared cap.
    const bad = el.validity?.badInput === true
    const next = capDraft.trim() === '' && !bad ? null : Number(capDraft)
    if (bad || (next !== null && !(Number.isFinite(next) && next >= 0))) {
      setCapInvalid(true)
      return
    }
    setCapInvalid(false)
    if (next === savedCap) return setCapDraft(null)
    if (await setAgent(slug, agent, savedModel, next)) setCapDraft(null)
  }

  return (
    <div className="opnode nodrag nowheel" onKeyDown={stop_} onKeyUp={stop_}>
      <div className="opnode-row">
        <span className={`opnode-state opnode-state-${state}`}>
          {running ? `${state} · ${AGENT_LABEL[agent]}` : state}
        </span>
        <button onClick={() => (running ? stop(slug) : start(slug))}>
          {running ? 'Stop operator' : 'Start operator'}
        </button>
        <button onClick={togglePane}>Open terminal</button>
      </div>
      <div className="opnode-row">
        <label>
          Agent{' '}
          <select
            value={agent}
            disabled={running}
            onChange={(e) => {
              const next = e.target.value as OperatorAgent
              // An OpenCode model (provider/model) means nothing to Codex: it starts on its default.
              void setAgent(slug, next, next === 'codex' ? '' : savedModel, savedCap)
            }}
          >
            <option value="claude_code">{AGENT_LABEL.claude_code}</option>
            <option value="opencode">{AGENT_LABEL.opencode}</option>
            <option value="codex">{AGENT_LABEL.codex}</option>
          </select>
        </label>
        {agent !== 'claude_code' && (
          <label>
            Model{' '}
            <input
              list={agent === 'opencode' ? `opnode-models-${slug}` : undefined}
              placeholder={agent === 'codex' ? 'Codex default' : undefined}
              disabled={running}
              value={modelDraft ?? savedModel}
              onChange={(e) => setModelDraft(e.target.value)}
              onBlur={saveModel}
              onKeyDown={(e) => e.key === 'Enter' && saveModel()}
            />
            {agent === 'opencode' && (
              <datalist id={`opnode-models-${slug}`}>
                {suggestions.map((m) => (
                  <option key={m} value={m} />
                ))}
              </datalist>
            )}
          </label>
        )}
      </div>
      {agent === 'opencode' && savedModel.includes('/') && (
        <ModelDetails
          provider={savedModel.slice(0, savedModel.indexOf('/'))}
          model={savedModel.slice(savedModel.indexOf('/') + 1)}
          locked={running}
        />
      )}
      {agent === 'opencode' && (
        <div className="opnode-row">
          <label>
            Cap per Start ($){' '}
            <input
              type="number"
              min={0}
              step={0.5}
              disabled={running}
              value={capDraft ?? (savedCap === null ? '' : String(savedCap))}
              aria-invalid={capInvalid || undefined}
              onChange={(e) => {
                setCapDraft(e.target.value)
                setCapInvalid(false)
              }}
              onBlur={(e) => void saveCap(e.currentTarget)}
              onKeyDown={(e) => e.key === 'Enter' && void saveCap(e.currentTarget)}
            />
          </label>
          {capInvalid && <div className="opnode-error">{CAP_INVALID_NOTE}</div>}
        </div>
      )}
      {agent === 'opencode' && <div className="opnode-note">{KEY_NOTE}</div>}
      <div className="opnode-modes" role="group" aria-label="Operator mode">
        {MODES.map((m) => (
          <button
            key={m}
            aria-pressed={mode === m}
            className={mode === m ? 'opnode-mode on' : 'opnode-mode'}
            onClick={() => void setMode(slug, m)}
          >
            {m}
          </button>
        ))}
      </div>
      {state === 'disconnected' && (
        <div className="opnode-error">{DISCONNECTED_NOTE}</div>
      )}
      <div className="opnode-note">{MODE_NOTE[mode]}</div>
      <div className="opnode-note opnode-limit">{modeLimit(status)}</div>
      {!!status?.open_escalations && (
        <div className="opnode-row">
          <span className="opnode-note">Owner being paged ({status.open_escalations})</span>
          <button
            disabled={acking}
            onClick={async () => {
              setAcking(true)
              try {
                await acknowledge(slug)
              } finally {
                setAcking(false)
              }
            }}
          >
            Acknowledge
          </button>
        </div>
      )}
      {error && <div className="opnode-error">{error}</div>}
      {!!status?.pending_wakes && <div className="opnode-note">pending wakes: {status.pending_wakes}</div>}
      {openWakes.length > 0 && (
        <div className="opnode-wakes">
          {openWakes.map((w, i) => (
            <div key={i} className="opnode-wake">{w.port} · {w.iteration}</div>
          ))}
          {mode === 'monitor' && <div className="opnode-note">Answering as owner</div>}
          {outputs.map((o) => (
            <div key={o.name} className="opnode-emit">
              <input
                aria-label={o.name}
                placeholder={o.name}
                value={drafts[o.name] ?? ''}
                onChange={(e) => setDrafts({ ...drafts, [o.name]: e.target.value })}
              />
              <button
                aria-label={`Emit ${o.name}`}
                onClick={async () => {
                  if (await emit(o.name, drafts[o.name] ?? '')) {
                    setDrafts((d) => ({ ...d, [o.name]: '' }))
                  }
                }}
              >
                Emit
              </button>
            </div>
          ))}
          <button onClick={() => void done()}>Done</button>
        </div>
      )}
    </div>
  )
}
