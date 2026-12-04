import { Fragment, useEffect, useRef, useState } from 'react'
import { isLive, useRun } from '../store/run'
import { boxKey, boxName, useWorkflow } from '../store/workflow'
import DogsBadge from './DogsBadge'
import FilesButton from './files/FilesButton'
import ProposalsBadge from './Proposals'
import { SettingsWindow } from './settings/SettingsWindow'
import SandboxNotice from './SandboxNotice'
import SuperOperatorButton from './SuperOperator'
import TicketsBadge from './Tickets'
import WorkflowPicker from './WorkflowPicker'
import { fmtElapsed, shortId } from './runpanel/format'

/** Current time in seconds, ticking once a second while `active`. */
function useNow(active: boolean): number {
  const [now, setNow] = useState(() => Date.now() / 1000)
  useEffect(() => {
    if (!active) return
    const tick = () => setNow(Date.now() / 1000)
    const first = setTimeout(tick, 0) // catch up right away after going live
    const every = setInterval(tick, 1000)
    return () => {
      clearTimeout(first)
      clearInterval(every)
    }
  }, [active])
  return now
}

function RunChip() {
  const run = useRun((s) => s.run)
  const status = useRun((s) => s.status)
  const done = useRun((s) => Object.values(s.nodes).filter((n) => n.status === 'done').length)
  const total = useWorkflow((s) => s.workflow?.nodes.length ?? 0)
  const stale = useRun((s) => s.connection === 'stale')
  const endReason = useRun((s) => s.endReason)
  const live = isLive(status) && !stale
  const now = useNow(live)
  if (!run) return null
  const end = live ? now : (run.finished_at ?? now)
  const tone =
    status === 'completed' || status === 'serving' ? 'ok' : status === 'failed' ? 'err' : live ? 'run' : 'muted'
  return (
    <span className={`chip chip-run-${tone}`} title={endReason ? `${status}: ${endReason}` : (status ?? '')}>
      run #{shortId(run.id)} · {status}
      {stale ? ' (stale)' : ''} · {fmtElapsed(end - run.started_at)} · {done}/{total} nodes
      {endReason && !live && <> · <span className="chip-run-reason">{endReason}</span></>}
    </span>
  )
}

/** Error/warning counts from validation; click to list `level · message · (node/edge id)`. */
function IssuesBadge() {
  const issues = useWorkflow((s) => s.issues)
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [open])

  if (!issues.length) return null
  const errors = issues.filter((i) => i.level === 'error').length
  const warnings = issues.length - errors
  const plural = (n: number, word: string) => `${n} ${word}${n > 1 ? 's' : ''}`
  const parts = [errors && plural(errors, 'error'), warnings && plural(warnings, 'warning')]
  return (
    <div className="issues" ref={ref}>
      <button
        type="button"
        className={`chip chip-issues ${errors ? 'chip-invalid' : 'chip-unsaved'}`}
        onClick={() => setOpen((o) => !o)}
        aria-haspopup="dialog"
        aria-expanded={open}
      >
        {errors ? '⨯' : '⚠'} {parts.filter(Boolean).join(' · ')}
      </button>
      {open && (
        <div className="issues-list" role="dialog" aria-label="Validation issues">
          {issues.map((i, k) => {
            const where = i.node_id ?? i.edge_id
            return (
              <div key={k} className={`issue issue-${i.level}`}>
                <span className="issue-level">{i.level}</span> · {i.message}
                {where && <span className="issue-where"> ({where})</span>}
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}

/** Where the canvas is while a box is open: `<workflow name> › <box name> · read-only`, one step per
 * nested box. An earlier step goes back to it. */
function BoxCrumbs() {
  const name = useWorkflow((s) => s.workflow?.name ?? '')
  const path = useWorkflow((s) => s.openPath)
  const boxes = useWorkflow((s) => s.openBoxes)
  if (!path.length) return null
  const closeBox = useWorkflow.getState().closeBox
  return (
    <nav className="box-crumbs" aria-label="Box path">
      <button type="button" className="crumb" onClick={() => closeBox(0)}>
        {name}
      </button>
      {path.map((id, i) => {
        const label = boxName(id, boxes[boxKey(path.slice(0, i + 1))])
        return (
          <Fragment key={i}>
            <span className="crumb-sep"> › </span>
            {i < path.length - 1 ? (
              <button type="button" className="crumb" onClick={() => closeBox(i + 1)}>
                {label}
              </button>
            ) : (
              <span className="crumb-here">{label}</span>
            )}
          </Fragment>
        )
      })}
      <span className="crumb-ro"> · read-only</span>
    </nav>
  )
}

const message = (err: unknown) => (err instanceof Error ? err.message : String(err))

function RunsMenu({ slug, onError }: { slug: string; onError: (message: string) => void }) {
  const [open, setOpen] = useState(false)
  const [loadFailed, setLoadFailed] = useState(false)
  const runs = useRun((s) => s.runs)
  const ref = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [open])

  const toggle = () => {
    if (!open) {
      setLoadFailed(false)
      useRun
        .getState()
        .loadRuns(slug)
        .catch((err: unknown) => {
          setLoadFailed(true)
          onError(`Failed to load runs: ${message(err)}`)
        })
    }
    setOpen((o) => !o)
  }

  return (
    <div className="runs-menu" ref={ref}>
      <button type="button" onClick={toggle} aria-haspopup="menu" aria-expanded={open}>
        Runs ▾
      </button>
      {open && (
        <div className="runs-list" role="menu">
          {loadFailed ? (
            <div className="runs-empty runs-failed">Failed to load runs</div>
          ) : (
            runs.length === 0 && <div className="runs-empty">No runs yet</div>
          )}
          {runs.map((r) => (
            <button
              key={r.id}
              type="button"
              role="menuitem"
              className="runs-item"
              onClick={() => {
                setOpen(false)
                useRun
                  .getState()
                  .attach(r.id)
                  .catch((err: unknown) => onError(`Failed to open run #${shortId(r.id)}: ${message(err)}`))
              }}
            >
              <span className="runs-id">#{shortId(r.id)}</span>
              <span className={`pill pill-${r.status}`}>{r.status}</span>
              <span className="runs-when">{new Date(r.started_at * 1000).toLocaleString()}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

export default function TopBar() {
  const name = useWorkflow((s) => s.workflow?.name ?? '')
  const slug = useWorkflow((s) => s.workflow?.slug ?? '')
  const saving = useWorkflow((s) => s.saving)
  const dirty = useWorkflow((s) => s.dirty)
  const invalid = useWorkflow((s) => s.issues.some((i) => i.level === 'error'))
  const runStatus = useRun((s) => s.status)
  const live = isLive(runStatus)
  const [error, setError] = useState<string | null>(null)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const runError = useRun((s) => s.error)
  const shownError = error ?? runError

  const status = saving ? 'saving…' : invalid ? 'invalid' : dirty ? 'unsaved' : 'saved'
  const chipClass = saving ? 'saving' : invalid ? 'invalid' : dirty ? 'unsaved' : 'saved'

  const act = (fn: () => Promise<void>) => async () => {
    setError(null)
    try {
      if (!live && useWorkflow.getState().dirty) await useWorkflow.getState().save() // run what is on screen
      await fn()
    } catch (err) {
      setError(message(err))
    }
  }
  const run = useRun.getState()

  return (
    <div className="topbar">
      {slug ? <WorkflowPicker slug={slug} name={name} /> : <span className="topbar-name">Harness Canvas</span>}
      <BoxCrumbs />
      {name && <span className={`chip chip-${chipClass}`}>{status}</span>}
      <IssuesBadge />
      <RunChip />
      <SandboxNotice />
      {shownError && (
        <span className="topbar-error" title={shownError}>
          {shownError}
        </span>
      )}
      <div className="topbar-actions">
        <button type="button" disabled={!slug || live || invalid} onClick={act(() => run.start(slug))}>
          ▶ Run
        </button>
        <button
          type="button"
          disabled={!slug || (!live && invalid)}
          onClick={act(() => (live ? run.step() : run.start(slug, { step: true })))}
        >
          Step
        </button>
        <button type="button" disabled={!live} onClick={act(() => run.stop())}>
          ■ Stop
        </button>
        {slug && <RunsMenu slug={slug} onError={setError} />}
        <SuperOperatorButton />
        <DogsBadge />
        <ProposalsBadge />
        <TicketsBadge />
        {slug && <FilesButton slug={slug} />}
        <button type="button" onClick={() => setSettingsOpen(true)} aria-haspopup="dialog">
          Settings
        </button>
      </div>
      {settingsOpen && <SettingsWindow onClose={() => setSettingsOpen(false)} />}
    </div>
  )
}
