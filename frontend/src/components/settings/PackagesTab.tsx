import { useCallback, useEffect, useState } from 'react'
import { ApiError, api } from '../../api/client'
import type { PackageBuild, PackageInstance, WorkflowListItem } from '../../types'
import { SecretBox, message } from './WebhooksTab'

const NAME_RULE = 'an instance name is a lowercase letter then up to 23 lowercase letters, digits or dashes'
const NAME_RE = /^[a-z][a-z0-9-]{0,23}$/
const DELETE_WARNING = 'The instance is forgotten here; its heartbeats are refused from then on.'
const when = (t: number | null) => (t == null ? 'never' : new Date(t * 1000).toLocaleString())
const kb = (n: number) => (n < 1024 * 1024 ? `${Math.max(1, Math.round(n / 1024))} KB` : `${(n / 1024 / 1024).toFixed(1)} MB`)

/** A refused build's problems as the server lists them; anything else is its message. */
function problemsOf(e: unknown): string[] {
  if (e instanceof ApiError && e.detail && typeof e.detail === 'object' && 'problems' in e.detail) {
    const p = (e.detail as { problems: unknown }).problems
    if (Array.isArray(p)) return p.map(String)
  }
  return [message(e)]
}

function InstanceRow({ inst, onChanged }: { inst: PackageInstance; onChanged: () => Promise<void> }) {
  const [confirm, setConfirm] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const remove = async () => {
    try {
      await api.deletePackageInstance(inst.name)
      await onChanged()
    } catch (e) {
      setError(message(e))
    }
  }
  return (
    <section className="settings-prov" role="group" aria-label={`Instance ${inst.name}`}>
      <div className="settings-prov-h">
        <span className="settings-prov-name">{inst.name}</span>
        <span className="settings-chip">
          {inst.slug} v{inst.version}
        </span>
        <span className="settings-chip">{inst.state}</span>
        <span className="settings-hint">Last heartbeat: {when(inst.last_beat_at)}</span>
        <button type="button" className="settings-ghost settings-danger" onClick={() => setConfirm(true)}>
          Delete
        </button>
      </div>
      {confirm && (
        <div className="settings-hint">
          {DELETE_WARNING}{' '}
          <button type="button" aria-label="Confirm delete instance" onClick={() => void remove()}>
            Delete instance
          </button>
          <button type="button" className="settings-ghost" onClick={() => setConfirm(false)}>
            Cancel
          </button>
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

/** Settings → Packages: build a workflow into a package, download it, and watch the instances running it. */
export function PackagesTab() {
  const [builds, setBuilds] = useState<PackageBuild[] | null>(null)
  const [instances, setInstances] = useState<PackageInstance[] | null>(null)
  const [workflows, setWorkflows] = useState<WorkflowListItem[]>([])
  const [error, setError] = useState<string | null>(null)
  const [slug, setSlug] = useState('')
  const [problems, setProblems] = useState<string[]>([])
  const [building, setBuilding] = useState(false)
  const [name, setName] = useState('')
  const [pick, setPick] = useState('')
  const [addError, setAddError] = useState<string | null>(null)
  const [secret, setSecret] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const [b, i] = await Promise.all([api.packages(), api.packageInstances()])
      setBuilds(b)
      setInstances(i)
      setError(null)
    } catch (e) {
      setError(message(e))
    }
  }, [])
  useEffect(() => {
    void load()
    api.workflows().then(setWorkflows).catch((e) => setError(message(e)))
  }, [load])

  const chosen = slug || workflows[0]?.slug || ''
  const build = async () => {
    if (!chosen) return setProblems(['There is no workflow to package.'])
    setBuilding(true)
    setProblems([])
    try {
      await api.buildPackage(chosen)
      await load()
    } catch (e) {
      setProblems(problemsOf(e))
    } finally {
      setBuilding(false)
    }
  }

  const choices = (builds ?? []).map((b) => `${b.slug}@${b.version}`)
  const chosenBuild = pick || choices[0] || ''
  const addInstance = async () => {
    const wanted = name.trim()
    if (!wanted) return setAddError('Give the instance a name.')
    if (!NAME_RE.test(wanted)) return setAddError(NAME_RULE)
    const found = (builds ?? []).find((b) => `${b.slug}@${b.version}` === chosenBuild)
    if (!found) return setAddError('Build a package first.')
    setAddError(null)
    try {
      const made = await api.addPackageInstance(wanted, found.slug, found.version)
      setName('')
      setSecret(made.secret)
      await load()
    } catch (e) {
      const status = e instanceof ApiError ? e.status : 0
      setAddError(status === 404 ? 'There is no such build.' : status === 409 ? `an instance named ${wanted} exists` : message(e))
    }
  }

  const bySlug = new Map<string, PackageBuild[]>()
  for (const b of builds ?? []) bySlug.set(b.slug, [...(bySlug.get(b.slug) ?? []), b])

  return (
    <div className="settings-panel">
      <div className="settings-toolbar">
        <select aria-label="Workflow to package" value={chosen} onChange={(e) => setSlug(e.target.value)}>
          {workflows.map((w) => (
            <option key={w.slug} value={w.slug}>
              {w.name}
            </option>
          ))}
        </select>
        <button type="button" disabled={building} onClick={() => void build()}>
          Package
        </button>
        <button type="button" className="settings-ghost" onClick={() => void load()}>
          Refresh
        </button>
      </div>
      {problems.length > 0 && (
        <div className="settings-err" role="alert">
          <div>The workflow cannot be packaged yet:</div>
          <ul>
            {problems.map((p, i) => (
              <li key={i}>{p}</li>
            ))}
          </ul>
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
      <h3>Builds</h3>
      {builds && builds.length === 0 && <div className="settings-none">No packages built yet.</div>}
      {[...bySlug].map(([s, rows]) => (
        <section key={s} className="settings-prov" role="group" aria-label={`Builds of ${s}`}>
          <div className="settings-prov-h">
            <span className="settings-prov-name">{workflows.find((w) => w.slug === s)?.name ?? s}</span>
          </div>
          {rows.map((b) => (
            <div key={b.version} className="settings-hint">
              v{b.version} · revision {b.revision} · {when(b.built_at)} · {kb(b.size)} · {b.manifest.nodes?.length ?? 0} nodes
              {!!b.manifest.left_out?.length && (
                <>
                  {' · '}
                  <span title={b.manifest.left_out.join(', ')}>
                    {b.manifest.left_out.length} Display {b.manifest.left_out.length === 1 ? 'node' : 'nodes'} left out
                  </span>
                </>
              )}{' '}
              <a href={api.packageArchiveUrl(b.slug, b.version)} download>
                Download
              </a>
            </div>
          ))}
        </section>
      ))}
      <h3>Instances</h3>
      <div className="settings-toolbar">
        <input
          aria-label="Instance name"
          value={name}
          placeholder="Instance name, e.g. box-1"
          onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') void addInstance()
          }}
        />
        <select aria-label="Package version" value={chosenBuild} onChange={(e) => setPick(e.target.value)}>
          {choices.map((c) => (
            <option key={c} value={c}>
              {c.replace('@', ' v')}
            </option>
          ))}
        </select>
        <button type="button" onClick={() => void addInstance()}>
          Add instance
        </button>
      </div>
      {addError && (
        <div className="settings-err" role="alert">
          {addError}
        </div>
      )}
      {secret && <SecretBox secret={secret} onClose={() => setSecret(null)} />}
      {instances && instances.length === 0 && <div className="settings-none">No instances yet.</div>}
      {instances?.map((i) => (
        <InstanceRow key={i.name} inst={i} onChanged={load} />
      ))}
    </div>
  )
}
