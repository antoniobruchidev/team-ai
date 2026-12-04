import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { api, apiMessage, SUPER_SLUG } from '../api/client'
import { connectHanded, superTerminalSocketUrl } from '../api/ws'
import { createHanded, HandedContext, type HandedStore } from '../store/handed'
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

type MenuName = 'incidents' | 'files'

/** A button in the window header that opens a panel under the header, over the body. Only the owner of
 * `open` decides which one is open; a click outside or Escape closes it (and Escape stops there, so the
 * window is not hidden). `data-no-drag` keeps the header from starting a drag from the button or the panel. */
function HeaderMenu({ label, count, alert, open, onToggle, onClose, children }: {
  label: string
  count?: number
  alert?: boolean
  open: boolean
  onToggle: () => void
  onClose: () => void
  children: ReactNode
}) {
  const wrap = useRef<HTMLSpanElement>(null)
  useEffect(() => {
    if (!open) return
    const onDown = (e: PointerEvent) => {
      if (!wrap.current?.contains(e.target as Node)) onClose()
    }
    // capture on the document: it runs before the window's own Escape handler, which it then never reaches
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      e.stopPropagation()
      e.preventDefault()
      onClose()
    }
    document.addEventListener('pointerdown', onDown, true)
    document.addEventListener('keydown', onKey, true)
    return () => {
      document.removeEventListener('pointerdown', onDown, true)
      document.removeEventListener('keydown', onKey, true)
    }
  }, [open, onClose])

  return (
    <span ref={wrap} className="super-menu" data-no-drag>
      <button
        type="button"
        className={alert ? 'super-menu-alert' : undefined}
        aria-haspopup="true"
        aria-expanded={open}
        onClick={onToggle}
      >
        {count ? `${label} (${count})` : label}
      </button>
      {open && (
        <div className="super-menu-panel" role="region" aria-label={label}>
          {children}
        </div>
      )}
    </span>
  )
}

/** The Files menu of the header: what the super-operator showed the owner, kept live from the `super` workflow
 * socket. The store is the window's own, so the open workflow's Files never see these. */
function SuperFiles({ store, open: menuOpen, onToggle, onClose }: { store: HandedStore; open: boolean; onToggle: () => void; onClose: () => void }) {
  const files = store((s) => s.files)

  useEffect(() => {
    const refetch = () => void store.getState().load(SUPER_SLUG).catch(() => {})
    refetch()
    const conn = connectHanded(SUPER_SLUG, (f) => store.getState().received(f), refetch)
    return () => conn.close()
  }, [store])

  return (
    <HandedContext.Provider value={store}>
      <HeaderMenu label="Files" count={files.length} open={menuOpen} onToggle={onToggle} onClose={onClose}>
        <div className="super-files">
          {files.length === 0 && <div className="super-note">Nothing handed to you yet.</div>}
          {files.map((f) => (
            <button
              key={f.id}
              type="button"
              className="super-file"
              onClick={() => {
                store.getState().openFile(f.id)
                onClose()
              }}
            >
              <span className="super-file-title">{f.title}</span>
              <span className="super-file-path">{f.path}</span>
            </button>
          ))}
        </div>
      </HeaderMenu>
    </HandedContext.Provider>
  )
}

/** The file windows, outside the Super window's header: their events must not reach its drag and Escape handlers. */
function SuperFileWindows({ store }: { store: HandedStore }) {
  const files = store((s) => s.files)
  const open = store((s) => s.open)
  return (
    <HandedContext.Provider value={store}>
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
    <div className="super-incidents">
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
    </div>
  )
}

function SuperWindow({ status, onChange, onClose, workflowsOpen, onWorkflowsOpen }: {
  status: SuperStatus | null
  onChange: (s: SuperStatus) => void
  onClose: () => void
  workflowsOpen: boolean
  onWorkflowsOpen: (open: boolean) => void
}) {
  const [menu, setMenu] = useState<MenuName | null>(null)
  const [handed] = useState(createHanded)
  const closeMenu = useCallback(() => setMenu(null), [])
  const toggle = (name: MenuName) => () => setMenu((m) => (m === name ? null : name))
  const [rows, setRows] = useState<SuperOperatorRow[] | null>(null)
  const [incidents, setIncidents] = useState<Incident[] | null>(null)
  const [incidentsError, setIncidentsError] = useState<string | null>(null)
  const [clearing, setClearing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const running = status !== null && status.state !== 'stopped'
  const liveIncidents = (incidents ?? []).filter((i) => i.state !== 'closed')
  const waiting = (rows ?? []).reduce((n, r) => n + r.pending_wakes, 0)
  const workflowsLabel = `Workflows${rows ? ` (${rows.length})` : ''}${waiting > 0 ? ` · ${waiting} waiting` : ''}`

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
    <>
    <FloatingWindow
      title="Super-operator"
      size={{ w: 1100, h: 780 }}
      subtitle={status ? STATE_LABEL[status.state] : '…'}
      className="super-window"
      onClose={onClose}
      closeLabel="Hide"
      closeTitle="Hide the window; the super-operator keeps running"
      actions={
        <>
          {running ? (
            <button type="button" disabled={busy} onClick={() => void act(api.stopSuper)}>Stop</button>
          ) : (
            <button type="button" disabled={busy || status === null} onClick={() => void act(api.startSuper)}>Start</button>
          )}
          <HeaderMenu
            label="Incidents"
            count={liveIncidents.length}
            alert={liveIncidents.some((i) => i.state === 'handed')}
            open={menu === 'incidents'}
            onToggle={toggle('incidents')}
            onClose={closeMenu}
          >
            <Incidents list={incidents} busy={busy || clearing} error={incidentsError} onClear={(i) => void clear(i)} />
          </HeaderMenu>
          <SuperFiles store={handed} open={menu === 'files'} onToggle={toggle('files')} onClose={closeMenu} />
        </>
      }
    >
      <div className={`super-body${workflowsOpen ? ' super-split' : ''}`}>
        <p className="super-note">
          Runs as your own user on this machine, not in the Operators' restricted account.
          {status && status.unread > 0 && ` ${status.unread} message${status.unread === 1 ? '' : 's'} from Operators waiting.`}
          {running && !status?.channel && ' Not connected to the Operators yet.'}
        </p>
        {error && <p className="super-error" role="alert">{error}</p>}
        <section className="super-workflows">
          <button type="button" className="super-workflows-head" aria-expanded={workflowsOpen} onClick={() => onWorkflowsOpen(!workflowsOpen)}>
            <span aria-hidden="true">{workflowsOpen ? '▾' : '▸'}</span> {workflowsLabel}
          </button>
          {workflowsOpen && (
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
          )}
        </section>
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
    <SuperFileWindows store={handed} />
    </>
  )
}

/** The navbar's entry to the super-operator: its state at a glance, and its window. */
export default function SuperOperatorButton() {
  const [status, setStatus] = useState<SuperStatus | null>(null)
  const [open, setOpen] = useState(false)
  // kept here, above the window, so hiding and showing it keeps the choice; never stored
  const [workflowsOpen, setWorkflowsOpen] = useState(false)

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
      {open && (
        <SuperWindow
          status={status}
          onChange={setStatus}
          onClose={() => setOpen(false)}
          workflowsOpen={workflowsOpen}
          onWorkflowsOpen={setWorkflowsOpen}
        />
      )}
    </>
  )
}
