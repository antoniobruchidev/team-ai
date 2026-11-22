import { useCallback, useEffect, useState } from 'react'
import { api } from '../../api/client'
import type { AgentProfile } from '../../types'

/** The actions a profile may allow, in the backend's order (`ACTIONS` in app/agents/profiles.py). */
export const ACTION_LABELS: Record<string, string> = {
  rerun_step: 'Rerun a step',
  run_tests: "Run the box's tests",
  restart_service: 'Restart its service',
  stop_service: 'Stop its service',
}
const ACTIONS = Object.keys(ACTION_LABELS)

/** The Claude Code tool groups a profile may give its agent (`TOOLS` in app/agents/profiles.py). */
export const TOOL_LABELS: Record<string, string> = {
  web: 'Web: search and fetch',
  files: 'Files: read what the Operator can read; write without asking only in step scratch folders',
}
const TOOLS = Object.keys(TOOL_LABELS)
export const TOOLS_REACH_AT_START = "A change to a profile's tools reaches a running Operator at its next Start."
export const TOOLS_WHOLE_SESSION =
  'Tools apply to the whole Operator session: web lets the Operator itself search and fetch without asking, in monitor mode too.'

export const EVERY_PROFILE_READS = "Every profile can read its box's runs, logs, inside and service logs."

/** The backend's NAME_RE; its own message is shown when it refuses a name anyway. */
const NAME_RE = /^[a-z][a-z0-9-]{0,23}$/
const NAME_RULE = 'A profile name is a lowercase letter then up to 23 lowercase letters, digits or dashes.'

const message = (e: unknown) => (e instanceof Error ? e.message : String(e))
const sameActions = (a: string[], b: string[]) => a.length === b.length && a.every((x) => b.includes(x))

const allows = (n: number) => (n === 0 ? 'read only' : `${n} allowed`)

function ProfileRow({ profile, onChanged, startOpen }: { profile: AgentProfile; onChanged: () => Promise<void>; startOpen: boolean }) {
  const [open, setOpen] = useState(startOpen) // collapsed by default: a long list would not fit the window
  const [draft, setDraft] = useState<string[]>(profile.actions)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [tools, setTools] = useState<string[]>(profile.tools)
  const saved = profile.actions.join(',') // a reload with the same actions keeps unsaved ticks
  useEffect(() => setDraft(saved ? saved.split(',') : []), [saved])
  const savedTools = profile.tools.join(',')
  useEffect(() => setTools(savedTools ? savedTools.split(',') : []), [savedTools])

  const toggle = (action: string) =>
    setDraft((d) => (d.includes(action) ? d.filter((x) => x !== action) : [...d, action]))
  const toggleTool = (tool: string) =>
    setTools((d) => (d.includes(tool) ? d.filter((x) => x !== tool) : [...d, tool]))
  const act = async (call: () => Promise<unknown>) => {
    setBusy(true)
    setError(null)
    try {
      await call()
      await onChanged()
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
    }
  }
  const save = () => act(() => api.putAgentProfile(profile.name, ACTIONS.filter((a) => draft.includes(a)), TOOLS.filter((t) => tools.includes(t))))
  const remove = () => act(() => api.deleteAgentProfile(profile.name))

  return (
    <section className="settings-prov" role="group" aria-label={profile.name}>
      <div className="settings-prov-h">
        <button
          type="button"
          className="settings-ghost"
          aria-expanded={open}
          aria-label={`${open ? 'Collapse' : 'Expand'} ${profile.name}`}
          onClick={() => setOpen(!open)}
        >
          {open ? '▾' : '▸'}
        </button>
        <span className="settings-prov-name">{profile.name}</span>
        <span className="settings-chip">{allows(profile.actions.length + profile.tools.length)}</span>
        <button
          type="button"
          className="settings-pri"
          disabled={busy || (sameActions(draft, profile.actions) && sameActions(tools, profile.tools))}
          onClick={() => void save()}
        >
          Save
        </button>
        <button type="button" className="settings-ghost settings-danger" disabled={busy} onClick={() => void remove()}>
          Delete
        </button>
      </div>
      {open && (
        <div className="settings-prov-b">
          {ACTIONS.map((a) => (
            <label key={a} className="settings-switch">
              <input type="checkbox" checked={draft.includes(a)} disabled={busy} onChange={() => toggle(a)} />
              {ACTION_LABELS[a]}
            </label>
          ))}
          {TOOLS.map((t) => (
            <label key={t} className="settings-switch">
              <input type="checkbox" checked={tools.includes(t)} disabled={busy} onChange={() => toggleTool(t)} />
              {TOOL_LABELS[t]}
            </label>
          ))}
          <div className="settings-hint">{TOOLS_REACH_AT_START}</div>
          <div className="settings-hint">{TOOLS_WHOLE_SESSION}</div>
        </div>
      )}
      {error && (
        <div className="settings-err" role="alert">
          {error}
        </div>
      )}
    </section>
  )
}

/** Settings → Agents: the permission profiles a box's agent acts under. */
export function AgentsTab() {
  const [profiles, setProfiles] = useState<AgentProfile[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [name, setName] = useState('')
  const [newError, setNewError] = useState<string | null>(null)
  const [created, setCreated] = useState<string | null>(null) // the one just made opens, to be ticked

  const load = useCallback(async () => {
    try {
      setProfiles(await api.agentProfiles())
      setError(null)
    } catch (e) {
      setError(message(e))
    }
  }, [])
  useEffect(() => {
    void load()
  }, [load])

  const create = async () => {
    const wanted = name.trim()
    if (!NAME_RE.test(wanted)) return setNewError(NAME_RULE)
    if (profiles?.some((p) => p.name === wanted)) return setNewError(`Profile ${wanted} exists already.`)
    setNewError(null)
    try {
      await api.putAgentProfile(wanted, []) // a new profile starts read only
      setName('')
      setCreated(wanted)
      await load()
    } catch (e) {
      setNewError(message(e))
    }
  }

  return (
    <div className="settings-panel">
      <div className="settings-toolbar">
        <input
          aria-label="Profile name"
          value={name}
          placeholder="e.g. watch"
          onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') void create()
          }}
        />
        <button type="button" onClick={() => void create()}>
          New profile
        </button>
      </div>
      {newError && (
        <div className="settings-err" role="alert">
          {newError}
        </div>
      )}
      {error && (
        <div className="settings-err" role="alert">
          {error}
          <button type="button" onClick={() => void load()}>
            Retry
          </button>
        </div>
      )}
      <div className="settings-hint">{EVERY_PROFILE_READS}</div>
      {profiles && (
        <div className="settings-scroll">
          {profiles.length === 0 && <div className="settings-none">No profiles yet.</div>}
          {profiles.map((p) => (
            <ProfileRow key={p.name} profile={p} onChanged={load} startOpen={p.name === created} />
          ))}
        </div>
      )}
    </div>
  )
}
