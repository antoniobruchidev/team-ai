import { useEffect, useRef, useState } from 'react'
import { deployOpsApi } from '../../api/client'
import type { Deployment, DeployRun, DeployRunEvent, PackageBuild, ServerService } from '../../types'
import { copyText } from '../copyText'
import { KeyFields, allFilled, formatBytes, pick, problemsOf, serviceAddresses } from './DeployKeys'

/** The `…ing` states: an operation is running; the list polls while one shows. */
export const isRunning = (state: string) => state.endsWith('ing')

const STATE_WORDS: Record<string, string> = {
  deploying: 'deploying',
  updating: 'updating',
  pushing: 'pushing settings',
  removing: 'removing',
  stopping: 'stopping',
  starting: 'starting',
  deployed: 'running',
  stopped: 'stopped',
  failed: 'failed',
}
const STATE_TONE: Record<string, string> = { deployed: 'settings-chip-ok', stopped: '', failed: 'settings-chip-err' }

const HEALTH: Record<string, [string, string]> = {
  ok: ['healthy', 'settings-chip-ok'],
  failing: ['failing', 'settings-chip-err'],
  silent: ['silent', 'settings-chip-warn'],
}

const when = (ts: number | null | undefined) => (ts ? new Date(ts * 1000).toLocaleString() : 'never')

function stateWords(d: Deployment): string {
  const words = STATE_WORDS[d.state] ?? d.state
  const step = d.step && d.step !== 'done' ? d.step : null
  if (step && isRunning(d.state)) return `${words}: ${step}`
  return step && d.state === 'failed' ? `failed at ${step}` : words
}

/** The key names a settings push may replace: the running version's providers and secrets, its agents'
 * provider, and `local:<id>` for each service it names whose entry on the server takes a key. `required`: those
 * service keys never sent (the push writes the server's entries as they are now, so it must carry them). */
export function pushableKeys(
  d: Deployment,
  builds: PackageBuild[],
  services: ServerService[] = [],
): { names: string[]; required: string[] } {
  const running = builds.find((b) => b.version === (d.healthy_version ?? d.version))
  const m = (running?.manifest ?? {}) as { providers?: unknown; secrets?: unknown; local_services?: unknown }
  const list = (v: unknown) => (Array.isArray(v) ? v.map(String) : [])
  const names = new Set([...list(m.providers).map((p) => `provider:${p}`), ...list(m.secrets).map((s) => `secret:${s}`)])
  if (d.agents?.provider) names.add(`provider:${d.agents.provider}`)
  const takes = new Set(services.filter((s) => s.takes_key && !s.absent).map((s) => s.id))
  const sent = new Set(d.local_keys ?? [])
  const required: string[] = []
  for (const sid of list(m.local_services)) {
    if (!takes.has(sid)) continue
    names.add(`local:${sid}`)
    if (!sent.has(sid)) required.push(`local:${sid}`)
  }
  return { names: [...names].sort(), required: required.sort() }
}

function RunsPanel({ d, onLoaded }: { d: Deployment; onLoaded: (runs: DeployRun[]) => void }) {
  const [runs, setRuns] = useState<DeployRun[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  const [events, setEvents] = useState<DeployRunEvent[] | null>(null)
  const wanted = useRef<string | null>(null) // the run whose events may still land; null once closed
  const loaded = useRef(onLoaded)
  loaded.current = onLoaded
  useEffect(() => {
    let live = true
    deployOpsApi
      .runs(d.server, d.slug)
      .then((r) => {
        if (!live) return
        setRuns(r.runs)
        loaded.current(r.runs)
      })
      .catch((e) => live && setError(problemsOf(e).join('; ')))
    return () => {
      live = false
      wanted.current = null
    }
  }, [d.server, d.slug])
  const show = (id: string) => {
    wanted.current = id
    setOpen(id)
    setEvents(null)
    deployOpsApi
      .run(d.server, d.slug, id)
      .then((r) => wanted.current === id && setEvents(r.events))
      .catch((e) => wanted.current === id && setError(problemsOf(e).join('; ')))
  }
  return (
    <div className="deployed-runs" aria-label={`Runs of ${d.slug}`}>
      {error && (
        <div className="settings-err deployed-alert" role="alert">
          {error}
        </div>
      )}
      {!runs && !error && <div className="settings-hint">Reading the runs from {d.server}…</div>}
      {runs && !runs.length && <div className="settings-none">No runs yet.</div>}
      {runs?.map((r) => (
        <button
          key={r.id}
          type="button"
          className={`deployed-run${open === r.id ? ' deployed-run-open' : ''}`}
          onClick={() => show(r.id)}
        >
          <code>{r.id}</code> <span>{r.status}</span> <span className="settings-hint">{when(r.start)}</span>
          {r.error && <span className="settings-err"> {r.error}</span>}
        </button>
      ))}
      {open && events && (
        <pre className="deployed-output" aria-label={`Events of ${open}`}>
          {events.map((e) => `${e.type ?? ''} ${e.node_id ?? ''} ${e.payload === undefined ? '' : JSON.stringify(e.payload)}`).join('\n')}
        </pre>
      )}
    </div>
  )
}

function PushForm({
  d,
  names,
  required,
  services,
  onDone,
}: {
  d: Deployment
  names: string[]
  /** Chosen and never unticked: keys the push must carry. */
  required: string[]
  services?: ServerService[]
  onDone: () => void
}) {
  const [chosen, setChosen] = useState<string[]>(required)
  const [keys, setKeys] = useState<Record<string, string>>({})
  const [destinations, setDestinations] = useState(false)
  const [rotate, setRotate] = useState(false)
  const [busy, setBusy] = useState(false)
  const [errors, setErrors] = useState<string[]>([])
  const toggle = (name: string) => {
    if (required.includes(name)) return
    if (chosen.includes(name)) {
      setChosen(chosen.filter((n) => n !== name))
      const { [name]: _drop, ...rest } = keys
      void _drop
      setKeys(rest)
    } else setChosen([...chosen, name].sort())
  }
  const ready = (chosen.length > 0 || destinations || rotate) && allFilled(chosen, keys) && !busy
  const push = async () => {
    const sent = pick(chosen, keys)
    setKeys({}) // the keys leave the page with this request
    setBusy(true)
    setErrors([])
    try {
      await deployOpsApi.push({ server: d.server, slug: d.slug, keys: sent, destinations, rotate_hook: rotate })
      setChosen(required)
      onDone()
    } catch (e) {
      setErrors(problemsOf(e))
    } finally {
      setBusy(false)
    }
  }
  const id = `push-${d.server}-${d.slug}`
  return (
    <div className="settings-edit deployed-form deployed-push">
      <div className="settings-hint">Writes the chosen settings to the package on {d.server} and restarts it.</div>
      {required.length > 0 && (
        <div className="settings-hint">
          A service on {d.server} now takes a key this package was never sent: the push sends it, so paste it below.
        </div>
      )}
      {names.map((n) =>
        required.includes(n) ? (
          <label key={n} className="settings-switch deployed-check">
            <input type="checkbox" aria-label={`Send ${n}`} checked disabled />
            Send {n} (required: never sent)
          </label>
        ) : (
          <label key={n} className="settings-switch deployed-check">
            <input type="checkbox" aria-label={`Replace ${n}`} checked={chosen.includes(n)} onChange={() => toggle(n)} />
            Replace {n}
          </label>
        ),
      )}
      <KeyFields idPrefix={id} names={chosen} keys={keys} onChange={setKeys} server={d.server} addresses={serviceAddresses(services)} />
      <label className="settings-switch deployed-check">
        <input type="checkbox" aria-label="Rewrite the destinations" checked={destinations} onChange={(e) => setDestinations(e.target.checked)} />
        Rewrite the destinations (sends the webhook secrets they post with)
      </label>
      <label className="settings-switch deployed-check">
        <input type="checkbox" aria-label="A new webhook secret" checked={rotate} onChange={(e) => setRotate(e.target.checked)} />
        A new webhook secret for the package
      </label>
      <div className="settings-edit-actions">
        <button type="button" disabled={!ready} onClick={() => void push()}>
          Push and restart
        </button>
      </div>
      {errors.length > 0 && (
        <div className="settings-err deployed-alert" role="alert">
          {errors.join('; ')}
        </div>
      )}
    </div>
  )
}

/** One deployed package: version, newer build, health, state, notes, and its buttons. */
export function PackageRow({
  d,
  builds,
  onChanged,
  onUpdate,
  connected = false,
  gone = false,
  services,
}: {
  d: Deployment
  builds: PackageBuild[]
  /** The services its server lists (absent on this machine, whose keys come from the owner's store). */
  services?: ServerService[]
  /** Its server answers (connected): only then is its last run read. */
  connected?: boolean
  /** Its server does not answer (known, not just unloaded): Forget this deployment is offered. */
  gone?: boolean
  onChanged: () => Promise<void> | void
  onUpdate: (d: Deployment, version: number) => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [panel, setPanel] = useState<'runs' | 'push' | 'remove' | 'forget' | null>(null)
  const [size, setSize] = useState<string | null>(null)
  const [secret, setSecret] = useState<string | null>(null)
  const [copied, setCopied] = useState<string | null>(null)
  const [lastRun, setLastRun] = useState<DeployRun | null>(null)
  const [runsTick, setRunsTick] = useState(0) // bumped after an action: read the last run again
  const settled = !isRunning(d.state)
  // The last run, read once from the server when the row shows (never on the 2 s poll), again when an
  // operation ends, after an action, and whenever Runs is opened.
  useEffect(() => {
    if (!connected || !settled) return
    let live = true
    deployOpsApi
      .runs(d.server, d.slug)
      .then((r) => live && setLastRun(r.runs[0] ?? null))
      .catch(() => {}) // Runs shows the reason; the row just shows no last run
    return () => {
      live = false
    }
  }, [connected, settled, d.server, d.slug, runsTick])
  // Any change to the row (a push, a poll, an operation) may have made a new secret: never show an old one.
  useEffect(() => {
    setSecret(null)
    setCopied(null)
  }, [d.state, d.updated_at, d.version])
  const forgetSecret = () => {
    setSecret(null)
    setCopied(null)
  }
  const mine = builds.filter((b) => b.slug === d.slug)
  const newest = mine.length ? Math.max(...mine.map((b) => b.version)) : null
  const newer = newest != null && newest > d.version ? newest : null
  // The backend's rule (update_above); an older backend: above the row's version.
  const floor = d.update_above === undefined ? d.version : d.update_above
  const updatable = newest != null && floor != null && newest > floor ? newest : null
  const startable = d.state === 'stopped' || (d.state === 'failed' && !!d.can_start)
  const running = isRunning(d.state)
  // The package listens on /hooks/<its manifest's webhook>, else its slug (the backend's rule).
  const hookOf = (mine.find((b) => b.version === (d.healthy_version ?? d.version))?.manifest ?? {}) as { webhook?: unknown }
  const hookUrl = `http://127.0.0.1:${d.port}/hooks/${typeof hookOf.webhook === 'string' && hookOf.webhook ? hookOf.webhook : d.slug}`
  const [health, healthTone] = d.health ? (HEALTH[d.health.state] ?? [d.health.state, '']) : ['no heartbeat yet', '']

  const act = async (call: () => Promise<unknown>) => {
    setBusy(true)
    setError(null)
    try {
      await call()
      forgetSecret()
      await onChanged()
      setRunsTick((n) => n + 1)
    } catch (e) {
      setError(problemsOf(e).join('; '))
    } finally {
      setBusy(false)
    }
  }
  const toggle = (p: 'runs' | 'push' | 'remove' | 'forget') => setPanel(panel === p ? null : p)
  const askRemove = () => {
    toggle('remove')
    setSize(null)
    deployOpsApi
      .size(d.server, d.slug)
      .then((n) => setSize(formatBytes(n)))
      .catch((e) => setSize(`the size is unknown (${problemsOf(e).join('; ')})`))
  }
  const showSecret = async () => {
    if (secret !== null) return setSecret(null)
    try {
      setSecret(await deployOpsApi.hookSecret(d.server, d.slug))
    } catch (e) {
      setError(problemsOf(e).join('; '))
    }
  }
  const copySecret = async () => {
    try {
      const s = await deployOpsApi.hookSecret(d.server, d.slug) // always the current one
      if (secret !== null) setSecret(s)
      setCopied((await copyText(s)) ? 'Copied' : 'Copy failed: use Show and copy it from there')
    } catch (e) {
      setError(problemsOf(e).join('; '))
    }
  }

  return (
    <section className="deployed-pkg" role="group" aria-label={`Package ${d.slug} on ${d.server}`}>
      <div className="deployed-pkg-h">
        <span className="settings-prov-name">{d.slug}</span>
        <span className="settings-chip">v{d.version}</span>
        {newer != null && <span className="settings-chip settings-chip-warn">v{newer} built</span>}
        <span className={`settings-chip ${STATE_TONE[d.state] ?? 'settings-chip-warn'}`}>{stateWords(d)}</span>
        <span className={`settings-chip ${healthTone}`}>{health}</span>
        <span className="settings-hint">last heartbeat {when(d.health?.last_beat_at)}</span>
        {lastRun && (
          <span className="settings-hint">
            last run {when(lastRun.start)} {lastRun.status}
          </span>
        )}
      </div>
      {d.port != null && (
        <div className="deployed-addr">
          <span className="settings-hint">Webhook URL on {d.server === 'local' ? 'this machine' : d.server}:</span>
          <code>{hookUrl}</code>
          <button
            type="button"
            className="settings-ghost"
            onClick={() =>
              void copyText(hookUrl).then((ok) => setCopied(ok ? 'Copied' : 'Copy failed: select the URL and copy it'))
            }
          >
            Copy webhook URL
          </button>
        </div>
      )}
      {d.error && (
        <div className={d.state === 'failed' ? 'settings-err deployed-alert' : 'settings-hint deployed-warn'}>{d.error}</div>
      )}
      {d.state === 'failed' && d.log.length > 0 && <pre className="deployed-output">{d.log.join('\n')}</pre>}
      {!!d.held?.length && (
        <div className="settings-hint deployed-warn">
          TeamAI still accepts the old secret of webhook {d.held.join(', ')} from this package.{' '}
          {d.held_destinations?.length
            ? `Paste the new secret into Settings → Webhooks → Destinations for ${d.held_destinations.join(', ')}, then push the destinations.`
            : 'It ends when a settings push with the destinations sends it the new one.'}
        </div>
      )}
      <div className="settings-edit-actions">
        {updatable != null && (
          <button type="button" disabled={busy || running} onClick={() => onUpdate(d, updatable)}>
            Update to v{updatable}
          </button>
        )}
        <button type="button" className="settings-ghost" aria-pressed={panel === 'runs'} onClick={() => toggle('runs')}>
          Runs
        </button>
        {d.state === 'deployed' && (
          <button type="button" className="settings-ghost" disabled={busy} onClick={() => void act(() => deployOpsApi.stop(d.server, d.slug))}>
            Stop
          </button>
        )}
        {startable && (
          <button type="button" className="settings-ghost" disabled={busy} onClick={() => void act(() => deployOpsApi.start(d.server, d.slug))}>
            Start
          </button>
        )}
        {(d.state === 'deployed' || d.state === 'stopped') && (
          <button type="button" className="settings-ghost" aria-pressed={panel === 'push'} disabled={busy} onClick={() => toggle('push')}>
            Settings push
          </button>
        )}
        <button type="button" className="settings-ghost" aria-pressed={secret !== null} onClick={() => void showSecret()}>
          {secret === null ? 'Show webhook secret' : 'Hide webhook secret'}
        </button>
        <button type="button" className="settings-ghost" onClick={() => void copySecret()}>
          Copy webhook secret
        </button>
        <button type="button" className="settings-ghost settings-danger" disabled={busy || running} onClick={askRemove}>
          Remove
        </button>
        {gone && (
          <button
            type="button"
            className="settings-ghost settings-danger"
            aria-pressed={panel === 'forget'}
            disabled={busy || running}
            onClick={() => toggle('forget')}
          >
            Forget this deployment
          </button>
        )}
      </div>
      {copied && <div className="settings-hint" role="status">{copied}</div>}
      {secret !== null && <code className="deployed-fp">{secret}</code>}
      {panel === 'remove' && (
        <div className="settings-hint deployed-warn">
          Removes the service, the package and its stored data ({size ?? '…'}), and its health instance.{' '}
          <button
            type="button"
            disabled={busy || size === null}
            onClick={() =>
              void act(async () => {
                await deployOpsApi.remove(d.server, d.slug)
                setPanel(null)
              })
            }
          >
            Remove package
          </button>
          <button type="button" className="settings-ghost" onClick={() => setPanel(null)}>
            Cancel
          </button>
        </div>
      )}
      {panel === 'forget' && gone && (
        <div className="settings-hint deployed-warn">
          Forget {d.slug} on {d.server}? TeamAI stops tracking it and does not contact the server. If the server comes
          back, the package may still be running there.{' '}
          <button
            type="button"
            disabled={busy}
            onClick={() =>
              void act(async () => {
                await deployOpsApi.forget(d.server, d.slug)
                setPanel(null)
              })
            }
          >
            Forget
          </button>
          <button type="button" className="settings-ghost" onClick={() => setPanel(null)}>
            Cancel
          </button>
        </div>
      )}
      {panel === 'runs' && <RunsPanel d={d} onLoaded={(runs) => setLastRun(runs[0] ?? null)} />}
      {panel === 'push' && (
        <PushForm
          d={d}
          {...pushableKeys(d, mine, services)}
          services={services}
          onDone={() => {
            setPanel(null)
            forgetSecret()
            void Promise.resolve(onChanged()).then(() => setRunsTick((n) => n + 1))
          }}
        />
      )}
      {error && (
        <div className="settings-err deployed-alert" role="alert">
          {error}
        </div>
      )}
    </section>
  )
}
