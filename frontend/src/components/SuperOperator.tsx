import { useCallback, useEffect, useState } from 'react'
import { api, apiMessage, SUPER_SLUG } from '../api/client'
import { connectHanded, superTerminalSocketUrl } from '../api/ws'
import { createHanded, HandedContext } from '../store/handed'
import { createShell, followDeviceLock, ShellContext } from '../store/shell'
import type { Incident, IncidentNote, SuperOperatorRow, SuperStatus } from '../types'
import FileWindow from './files/FileWindow'
import FloatingWindow from './FloatingWindow'
import ShellWindows from './shell/ShellWindow'
import TerminalPane from './TerminalPane'

const POLL_MS = 5_000

const STATE_LABEL: Record<SuperStatus['state'], string> = {
  stopped: 'stopped',
  starting: 'starting…',
  idle: 'idle',
  busy: 'working',
}

/** What an Operator's state means for the owner: `stopped` is the one that needs a Start. */
const OPERATOR_LABEL: Record<SuperOperatorRow['state'], string> = {
  stopped: 'not running',
  starting: 'starting…',
  idle: 'idle',
  busy: 'working',
  disconnected: 'not reachable',
}

/** What the super-operator showed the owner, kept live from the `super` workflow socket. Its own store:
 * the open workflow's Files never see these. */
function SuperFiles() {
  const [store] = useState(createHanded)
  const files = store((s) => s.files)
  const open = store((s) => s.open)

  useEffect(() => {
    const refetch = () => void store.getState().load(SUPER_SLUG).catch(() => {})
    refetch()
    const conn = connectHanded(SUPER_SLUG, (f) => store.getState().received(f), refetch)
    return () => conn.close()
  }, [store])

  return (
    <HandedContext.Provider value={store}>
      <div className="super-files">
        <div className="super-files-head">Files</div>
        {files.length === 0 && <div className="super-note">Nothing handed to you yet.</div>}
        {files.map((f) => (
          <button key={f.id} type="button" className="super-file" onClick={() => store.getState().openFile(f.id)}>
            <span className="super-file-title">{f.title}</span>
            <span className="super-file-path">{f.path}</span>
          </button>
        ))}
      </div>
      {open.map((id) => {
        const file = files.find((f) => f.id === id)
        return file ? <FileWindow key={id} slug={SUPER_SLUG} file={file} /> : null
      })}
    </HandedContext.Provider>
  )
}

/** The commands the super-operator handed over, in command windows of their own store. The unlock and
 * shell status are the device's, shared with the workflow's. */
function SuperCommands() {
  const [store] = useState(createShell)
  useEffect(() => followDeviceLock(store), [store])
  return (
    <ShellContext.Provider value={store}>
      <ShellWindows slug={SUPER_SLUG} title="Command from the super-operator" />
    </ShellContext.Provider>
  )
}

const NOTE_LABEL: Partial<Record<IncidentNote['kind'], string>> = {
  run: 'Run failed', fix: 'Fix', handed: 'Handed over', message: 'Message sent',
}
const CLEAR_ASK = 'Clear this incident? The super-operator will work on this workflow again.'
const at = (ts: number) => new Date(ts * 1000).toLocaleString()

/** An incident's reason and notes, the same for a live one and an earlier one. */
function IncidentSummary({ i }: { i: Incident }) {
  return (
    <>
      {i.reason && <div className="super-incident-reason">{`Reason: ${i.reason}`}</div>}
      <ul className="super-incident-notes">
        {i.notes.map((n) => (
          <li key={n.id}>
            <time>{at(n.at)}</time>{' '}
            {NOTE_LABEL[n.kind] && <><span className="super-incident-kind">{NOTE_LABEL[n.kind]}</span>{' '}</>}
            <span className="super-incident-text">{n.text}</span>
          </li>
        ))}
      </ul>
    </>
  )
}

/** What went wrong on each workflow and what was tried. Notes come from runs and the super-operator: plain text only. */
function Incidents({ list, busy, error, onClear }: { list: Incident[] | null; busy: boolean; error: string | null; onClear: (i: Incident) => void }) {
  const live = (list ?? []).filter((i) => i.state !== 'closed')
  const earlier = (list ?? []).filter((i) => i.state === 'closed')
  return (
    <section className="super-incidents" aria-label="Incidents">
      <div className="super-files-head">Incidents</div>
      {error && <p className="super-error" role="alert">{error}</p>}
      {list !== null && live.length === 0 && <div className="super-note">No workflow has failed.</div>}
      {live.map((i) => (
        <div key={i.id} className={`super-incident super-incident-${i.state}`}>
          <div className="super-incident-head">
            <strong>{i.slug}</strong>
            <span>{i.state === 'handed' ? 'Handed to you' : `${i.attempts} of 3 fix attempts · ${i.failures} failed runs`}</span>
            {i.state === 'handed' && (
              <button type="button" disabled={busy} aria-label="Clear" onClick={() => onClear(i)}>Clear</button>
            )}
          </div>
          <IncidentSummary i={i} />
        </div>
      ))}
      {earlier.length > 0 && (
        <details className="super-incident-earlier">
          <summary>Earlier</summary>
          {earlier.map((i) => (
            <div key={i.id} className="super-incident">
              <div className="super-incident-head">
                <strong>{i.slug}</strong>
                <span><time>{i.closed ? at(i.closed) : ''}</time>{i.closed_by ? ` · closed by ${i.closed_by}` : ''}</span>
              </div>
              <IncidentSummary i={i} />
            </div>
          ))}
        </details>
      )}
    </section>
  )
}

function SuperWindow({ status, onChange, onClose }: { status: SuperStatus | null; onChange: (s: SuperStatus) => void; onClose: () => void }) {
  const [rows, setRows] = useState<SuperOperatorRow[] | null>(null)
  const [incidents, setIncidents] = useState<Incident[] | null>(null)
  const [incidentsError, setIncidentsError] = useState<string | null>(null)
  const [clearing, setClearing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const running = status !== null && status.state !== 'stopped'

  const loadOperators = useCallback(async () => {
    try {
      setRows(await api.superOperators())
    } catch (err) {
      setError(apiMessage(err))
    }
  }, [])

  const loadIncidents = useCallback(async () => {
    try {
      setIncidents(await api.superIncidents())
      setIncidentsError(null)
    } catch (err) {
      setIncidentsError(apiMessage(err))
    }
  }, [])

  const loadRows = useCallback(() => Promise.all([loadOperators(), loadIncidents()]), [loadOperators, loadIncidents])

  const clear = async (i: Incident) => {
    if (clearing || !window.confirm(CLEAR_ASK)) return
    setClearing(true)
    setIncidentsError(null)
    try {
      setIncidents(await api.clearIncident(i.id))
    } catch (err) {
      setIncidentsError(apiMessage(err))
    } finally {
      setClearing(false)
    }
  }

  useEffect(() => {
    void loadRows()
    const timer = setInterval(() => void loadRows(), POLL_MS)
    return () => clearInterval(timer)
  }, [loadRows])

  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true)
    setError(null)
    try {
      const out = await fn()
      if (out && typeof out === 'object' && 'unread' in out) onChange(out as SuperStatus)
      await loadRows()
    } catch (err) {
      setError(apiMessage(err))
    } finally {
      setBusy(false)
    }
  }

  /** The same guard the super-operator's own tool has: only an Operator that is idle right now. */
  const stopIdle = async (row: SuperOperatorRow) => {
    const now = (await api.operator(row.slug)).state
    if (now !== 'idle') {
      throw new Error(`${row.name} was not stopped: its Operator is ${OPERATOR_LABEL[now]}, not idle. Stop it from its canvas.`)
    }
    await api.stopOperator(row.slug)
  }

  return (
    <FloatingWindow
      title="Super-operator"
      subtitle={status ? STATE_LABEL[status.state] : '…'}
      className="super-window"
      onClose={onClose}
      actions={
        running ? (
          <button type="button" disabled={busy} onClick={() => void act(api.stopSuper)}>Stop</button>
        ) : (
          <button type="button" disabled={busy || status === null} onClick={() => void act(api.startSuper)}>Start</button>
        )
      }
    >
      <div className="super-body">
        <p className="super-note">
          Runs as your own user on this machine, not in the Operators' restricted account.
          {status && status.unread > 0 && ` ${status.unread} message${status.unread === 1 ? '' : 's'} from Operators waiting.`}
          {running && !status?.channel && ' Not connected to the Operators yet.'}
        </p>
        {error && <p className="super-error" role="alert">{error}</p>}
        <table className="super-operators" aria-label="Workflow Operators">
          <thead>
            <tr><th>Workflow</th><th>Operator</th><th>Waiting</th><th /></tr>
          </thead>
          <tbody>
            {rows === null && <tr><td colSpan={4}>Loading…</td></tr>}
            {rows?.length === 0 && <tr><td colSpan={4}>No workflows yet.</td></tr>}
            {rows?.map((r) => (
              <tr key={r.slug}>
                <td title={r.slug}>{r.name}</td>
                <td className={`super-state super-state-${r.state}`}>{OPERATOR_LABEL[r.state]}</td>
                <td>{r.pending_wakes || ''}</td>
                <td>
                  {r.state === 'stopped' && (
                    <button
                      type="button"
                      disabled={busy}
                      aria-label={`Start the Operator of ${r.name}`}
                      onClick={() => void act(() => api.startOperator(r.slug))}
                    >
                      Start
                    </button>
                  )}
                  {r.state === 'idle' && (
                    <button
                      type="button"
                      disabled={busy}
                      aria-label={`Stop the Operator of ${r.name}`}
                      onClick={() => void act(() => stopIdle(r))}
                    >
                      Stop
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <Incidents list={incidents} busy={busy || clearing} error={incidentsError} onClear={(i) => void clear(i)} />
        <SuperFiles />
        <SuperCommands />
        {running ? (
          <div className="super-term">
            <TerminalPane slug={SUPER_SLUG} popout={false} fill socketUrl={superTerminalSocketUrl()} />
          </div>
        ) : (
          <p className="super-note">Start it to open its terminal.</p>
        )}
      </div>
    </FloatingWindow>
  )
}

/** The navbar's entry to the super-operator: its state at a glance, and its window. */
export default function SuperOperatorButton() {
  const [status, setStatus] = useState<SuperStatus | null>(null)
  const [open, setOpen] = useState(false)

  useEffect(() => {
    let gone = false
    const load = async () => {
      try {
        const next = await api.superStatus()
        if (!gone) setStatus(next)
      } catch {
        // the badge keeps its last state; the window shows errors of its own actions
      }
    }
    void load()
    const timer = setInterval(() => void load(), POLL_MS)
    return () => {
      gone = true
      clearInterval(timer)
    }
  }, [])

  const state = status?.state ?? 'stopped'
  return (
    <>
      <button
        type="button"
        className={`super-button super-button-${state}`}
        aria-haspopup="dialog"
        title={`Super-operator: ${STATE_LABEL[state]}`}
        onClick={() => setOpen((v) => !v)}
      >
        <span className="super-dot" aria-hidden="true" />
        Super
        {status && status.unread > 0 && <span className="super-unread">{status.unread}</span>}
        {status && (status.handed ?? 0) > 0 && <span className="super-unread super-handed" title="Handed to you">{status.handed}</span>}
      </button>
      {open && <SuperWindow status={status} onChange={setStatus} onClose={() => setOpen(false)} />}
    </>
  )
}
