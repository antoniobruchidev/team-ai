import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { api, deployOpsApi, deployerApi } from '../../api/client'
import type { Deployment, DeployListener, DeployServer, PackageBuild } from '../../types'
import { AddServerWizard, login } from './AddServerWizard'
import { DeployDialog } from './DeployDialog'
import { PackageRow, isRunning } from './DeployedPackages'
import { ServerEntries } from './ServerEntries'
import { message } from './WebhooksTab'

const LOCAL = 'local'
const FORGET_WARNING =
  'TeamAI forgets this server and its pinned host key. The team-ai user and anything on the server stay there.'

/** A state's words and colour. */
const CHIPS: Record<string, [string, string]> = {
  connected: ['connected', 'settings-chip-ok'],
  new: ['setup not finished', 'settings-chip-warn'],
  scanned: ['setup not finished', 'settings-chip-warn'],
  host_key_changed: ['host key changed', 'settings-chip-err'],
  unreachable: ['unreachable', 'settings-chip-err'],
  setup_old: ['setup is out of date', 'settings-chip-warn'],
}

function StateChip({ state }: { state: string }) {
  const [words, tone] = CHIPS[state] ?? [state, '']
  return <span className={`settings-chip ${tone}`}>{words}</span>
}

function ServerRow({
  server,
  onChanged,
  onContinue,
  onDeploy,
  children,
}: {
  server: DeployServer
  onChanged: () => Promise<void>
  onContinue: (s: DeployServer) => void
  onDeploy?: (name: string) => void
  children?: ReactNode
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const [forget, setForget] = useState(false)
  const [url, setUrl] = useState(server.teamai_url ?? '')
  const act = async (call: () => Promise<void>) => {
    setBusy(true)
    setError(null)
    setNote(null)
    try {
      await call()
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
    }
  }
  const test = () =>
    void act(async () => {
      const r = await deployerApi.test(server.name)
      if (r.error) setError(r.error)
      else if (r.info) setNote(`Answered: ${r.info.distro} · Python ${r.info.python} · deploy command v${r.info.helper}`)
      await onChanged()
    })
  const urlId = `srv-${server.name}-url`
  return (
    <section className="settings-prov" role="group" aria-label={`Server ${server.name}`}>
      <div className="settings-prov-h">
        <span className="settings-prov-name">{server.name}</span>
        <code className="deployed-login">{login(server.address, server.port)}</code>
        <StateChip state={server.state} />
      </div>
      <div className="settings-prov-b">
        <div className="settings-edit-actions">
          {server.state !== 'connected' && server.state !== 'unreachable' && (
            <button type="button" disabled={busy} onClick={() => onContinue(server)}>
              Continue setup
            </button>
          )}
          <button type="button" className="settings-ghost" disabled={busy} onClick={test}>
            Test connection
          </button>
          <button
            type="button"
            className="settings-ghost"
            disabled={busy || !onDeploy || server.state !== 'connected'}
            title={server.state !== 'connected' ? 'Finish the setup first' : undefined}
            onClick={() => onDeploy?.(server.name)}
          >
            Deploy…
          </button>
          <button type="button" className="settings-ghost settings-danger" disabled={busy} onClick={() => setForget(true)}>
            Forget
          </button>
        </div>
        {forget && (
          <div className="settings-hint">
            {FORGET_WARNING}{' '}
            <button
              type="button"
              aria-label="Confirm forget"
              disabled={busy}
              onClick={() =>
                void act(async () => {
                  await deployerApi.forget(server.name)
                  setForget(false)
                  await onChanged()
                })
              }
            >
              Forget server
            </button>
            <button type="button" className="settings-ghost" onClick={() => setForget(false)}>
              Cancel
            </button>
          </div>
        )}
        {server.services && <ServerEntries server={server} onChanged={() => void onChanged()} />}
        <div className="settings-edit deployed-form">
          <label htmlFor={urlId}>TeamAI's address for this server</label>
          <input
            id={urlId}
            aria-label="TeamAI's address for this server"
            value={url}
            placeholder="e.g. http://teamai.example.ts.net:7440"
            spellCheck={false}
            onChange={(e) => setUrl(e.target.value)}
          />
          <div className="settings-hint">
            Where this server's packages send heartbeats and webhook posts: TeamAI's tailnet address for a server on your
            tailnet, or the listener's address below for one outside it. Needed before a deploy.
          </div>
          <div className="settings-edit-actions settings-edit-go">
            <button
              type="button"
              disabled={busy || !url.trim() || url.trim() === (server.teamai_url ?? '')}
              onClick={() =>
                void act(async () => {
                  await deployerApi.setTeamaiUrl(server.name, url.trim())
                  await onChanged()
                })
              }
            >
              Save address
            </button>
          </div>
        </div>
        {note && (
          <div className="settings-hint" role="status">
            {note}
          </div>
        )}
        {error && (
          <div className="settings-err deployed-alert" role="alert">
            {error}
          </div>
        )}
        {children}
      </div>
    </section>
  )
}

function LocalRow({
  state,
  onChanged,
  onDeploy,
  children,
}: {
  state: string
  onChanged: () => Promise<void>
  onDeploy?: (name: string) => void
  children?: ReactNode
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [output, setOutput] = useState<string | null>(null)
  const setup = async () => {
    setBusy(true)
    setError(null)
    setOutput(null)
    try {
      const r = await deployerApi.setupLocal()
      if (r.ok) setOutput(r.output)
      else setError(r.output || 'The setup did not finish.')
      await onChanged()
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
    }
  }
  const ready = state === 'connected'
  return (
    <section className="settings-prov" role="group" aria-label="This machine">
      <div className="settings-prov-h">
        <span className="settings-prov-name">This machine</span>
        <span className={`settings-chip ${ready ? 'settings-chip-ok' : 'settings-chip-warn'}`}>{ready ? 'connected' : 'not set up'}</span>
      </div>
      {!ready && (
        <div className="settings-prov-b">
          <p className="settings-hint">
            Packages here run as the user team-ai, as on a server. The setup runs once as root: your desktop asks for your
            password.
          </p>
          <div className="settings-edit-actions">
            <button type="button" disabled={busy} onClick={() => void setup()}>
              Set up this machine
            </button>
          </div>
        </div>
      )}
      {ready && onDeploy && (
        <div className="settings-prov-b">
          <div className="settings-edit-actions">
            <button type="button" className="settings-ghost" onClick={() => onDeploy(LOCAL)}>
              Deploy…
            </button>
          </div>
        </div>
      )}
      {output && <pre className="deployed-output">{output}</pre>}
      {error && (
        <div className="settings-err deployed-alert" role="alert">
          <pre className="deployed-output">{error}</pre>
        </div>
      )}
      {children && <div className="settings-prov-b">{children}</div>}
    </section>
  )
}

function ListenerBlock() {
  const [listener, setListener] = useState<DeployListener | null>(null)
  const [port, setPort] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    deployerApi
      .listener()
      .then((l) => {
        setListener(l)
        setPort(l.port == null ? '' : String(l.port))
      })
      .catch((e) => setError(message(e)))
  }, [])
  const apply = async (enabled: boolean) => {
    const p = port.trim() === '' ? null : Number(port)
    if (enabled && (p == null || !Number.isInteger(p))) return setError('Give the listener a port.')
    setBusy(true)
    setError(null)
    try {
      setListener(await deployerApi.setListener(enabled, p))
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
    }
  }
  const on = listener?.enabled ?? false
  const status = !listener
    ? '…'
    : listener.running
      ? `Listening on 0.0.0.0:${listener.port}`
      : listener.enabled
        ? 'On, but not listening right now'
        : 'Off'
  return (
    <section className="settings-prov" role="group" aria-label="Listener for servers">
      <div className="settings-prov-h">
        <span className="settings-prov-name">Listener for servers</span>
        <span className={`settings-chip ${listener?.running ? 'settings-chip-ok' : ''}`}>{status}</span>
      </div>
      <div className="settings-prov-b">
        <p className="settings-hint">
          Only for servers outside your tailnet. TeamAI listens on 0.0.0.0 at this port and serves there just the two
          signed routes packages post to: their heartbeats and their webhook posts. Everything else stays on TeamAI's
          own address.
        </p>
        <div className="settings-edit deployed-form">
          <label htmlFor="listener-port">Port</label>
          <input
            id="listener-port"
            aria-label="Listener port"
            inputMode="numeric"
            value={port}
            placeholder="e.g. 7443"
            onChange={(e) => setPort(e.target.value)}
          />
          <label htmlFor="listener-on">Listening</label>
          <label className="settings-switch">
            <input id="listener-on" type="checkbox" aria-label="Listener on" checked={on} disabled={busy} onChange={() => void apply(!on)} />
            On
          </label>
          {on && (
            <div className="settings-edit-actions settings-edit-go">
              <button type="button" disabled={busy || port === String(listener?.port ?? '')} onClick={() => void apply(true)}>
                Move to this port
              </button>
            </div>
          )}
        </div>
        <p className="settings-hint deployed-warn">
          A router in front of this machine must forward this port to it: that is yours to set up. And without https in
          front (a reverse proxy with a certificate, also yours) the bodies travel readable, though the secrets never
          travel.
        </p>
        {error && (
          <div className="settings-err deployed-alert" role="alert">
            {error}
          </div>
        )}
      </div>
    </section>
  )
}

const POLL_MS = 2_000
const IDLE_POLL_MS = 30_000 // at rest: health and heartbeats change without an operation

type DialogFor = { server: string; mode: 'deploy' | 'update'; slug?: string; version?: number }

/** Settings → Deployed: the servers TeamAI deploys to with their packages, this machine, the listener, and
 * Add a server. Owner-only: every route behind it is the owner's, and only the owner sees an address. */
export function DeployedTab() {
  const [servers, setServers] = useState<DeployServer[] | null>(null)
  const [deployments, setDeployments] = useState<Deployment[]>([])
  const [builds, setBuilds] = useState<PackageBuild[]>([])
  const [error, setError] = useState<string | null>(null)
  const [resume, setResume] = useState<DeployServer | null>(null)
  const [wizardKey, setWizardKey] = useState(0)
  const [dialog, setDialog] = useState<DialogFor | null>(null)

  const [pollError, setPollError] = useState<string | null>(null)
  const loadDeployments = useCallback(async () => {
    try {
      setDeployments(await deployOpsApi.deployments())
      setPollError(null) // a read that works again: the old error is stale
    } catch (e) {
      setPollError(message(e))
    }
  }, [])
  const load = useCallback(async () => {
    try {
      setServers(await deployerApi.servers())
      setError(null)
    } catch (e) {
      setError(message(e))
    }
    await loadDeployments()
    try {
      setBuilds(await api.packages())
    } catch {
      setBuilds([]) // no newer-build chips; the rows still show
    }
  }, [loadDeployments])
  useEffect(() => {
    void load()
  }, [load])

  // While an operation runs, its row shows each step: poll fast until none does, then slowly.
  const busy = deployments.some((d) => isRunning(d.state))
  useEffect(() => {
    const every = setInterval(() => void loadDeployments(), busy ? POLL_MS : IDLE_POLL_MS)
    return () => clearInterval(every)
  }, [busy, loadDeployments])

  const onDeploy = (server: string) => setDialog({ server, mode: 'deploy' })
  // Reachable: connected, or connected with an old setup (the backend's USABLE).
  const connected = (server: string) =>
    (servers ?? []).some((s) => s.name === server && (s.state === 'connected' || s.state === 'setup_old'))
  const packagesOn = (server: string) =>
    deployments
      .filter((d) => d.server === server)
      .map((d) => (
        <PackageRow
          key={`${d.server}/${d.slug}`}
          d={d}
          builds={builds}
          connected={connected(server)}
          gone={servers !== null && !connected(server)}
          services={(servers ?? []).find((s) => s.name === server)?.services}
          onChanged={loadDeployments}
          onUpdate={(row, version) => setDialog({ server: row.server, mode: 'update', slug: row.slug, version })}
        />
      ))

  const localPackages = packagesOn(LOCAL)
  const remote = (servers ?? []).filter((s) => s.name !== LOCAL)
  const local = (servers ?? []).find((s) => s.name === LOCAL)
  const continueSetup = (s: DeployServer) => {
    setResume(s)
    setWizardKey((k) => k + 1)
  }

  return (
    <div className="settings-panel deployed-tab">
      {error && (
        <div className="settings-err deployed-alert" role="alert">
          {error}
          <button type="button" onClick={() => void load()}>
            Retry
          </button>
        </div>
      )}
      {pollError && (
        <div className="settings-err deployed-alert" role="alert">
          {pollError}
        </div>
      )}
      <div className="deployed-cols">
        <div className="deployed-list">
          <div className="settings-toolbar">
            <h3>Servers</h3>
            <button type="button" className="settings-ghost" onClick={() => void load()}>
              Refresh
            </button>
          </div>
          {servers && remote.length === 0 && <div className="settings-none">No servers yet: add one with the steps on the right.</div>}
          {remote.map((s) => (
            <ServerRow key={s.name} server={s} onChanged={load} onContinue={continueSetup} onDeploy={onDeploy}>
              {packagesOn(s.name)}
            </ServerRow>
          ))}
          <h3>This machine</h3>
          {servers && (
            <LocalRow state={local?.state ?? 'new'} onChanged={load} onDeploy={onDeploy}>
              {localPackages.length ? localPackages : null}
            </LocalRow>
          )}
          <h3>Reaching TeamAI from outside</h3>
          <ListenerBlock />
        </div>
        <div className="deployed-add">
          <AddServerWizard key={wizardKey} resume={resume} onChanged={() => void load()} />
        </div>
      </div>
      {dialog && (
        <DeployDialog
          key={`${dialog.server}/${dialog.mode}/${dialog.slug ?? ''}`}
          server={dialog.server}
          services={(servers ?? []).find((s) => s.name === dialog.server)?.services}
          mode={dialog.mode}
          slug={dialog.slug}
          version={dialog.version}
          onClose={() => setDialog(null)}
          onDone={() => {
            setDialog(null)
            void loadDeployments()
          }}
        />
      )}
    </div>
  )
}
