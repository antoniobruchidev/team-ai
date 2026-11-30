import { useEffect, useMemo, useRef, useState } from 'react'
import { ApiError, api, apiMessage } from '../api/client'
import { useTickets } from '../store/tickets'
import { useWindows } from '../store/windows'
import type { BuildVia, GitHubStatus, PreviewStatus, RoutineStatus, Ticket, TicketApproval, TicketAuth, TicketOutgoing, TicketRevision, TicketRow } from '../types'
import FloatingWindow from './FloatingWindow'
import GitHubDialog from './GitHubDialog'
import { lineDiff } from './lineDiff'
import Markdown from './Markdown'

const POLL_MS = 15_000

const isOpen = (r: TicketRow) => r.status === 'open'
const when = (iso?: string) => {
  if (!iso) return ''
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString()
}

/** Tickets that wait for the owner: open ones, and plan tickets approved or whose launch is unknown. */
const needsOwner = (r: TicketRow) =>
  isOpen(r) || (r.kind === 'plan' && (r.status === 'approved' || r.status === 'launch_unknown'))

/** Tickets that need the owner first; the server already sends newest first, and the sort keeps that order. */
function ordered(rows: TicketRow[]): TicketRow[] {
  return [...rows.filter(needsOwner), ...rows.filter((r) => !needsOwner(r))]
}

const message = (err: unknown) => {
  if (err instanceof ApiError && Array.isArray(err.detail)) {
    return err.detail.map((d) => (d && typeof d === 'object' && 'msg' in d ? String(d.msg) : String(d))).join('; ')
  }
  return err instanceof Error ? err.message : String(err)
}

/** Only links to GitHub, claude.ai and a preview Codespace (port 7441) are shown as links; anything else the file holds stays out of the page. */
const PREVIEW_LINK = /^https:\/\/[a-z0-9-]+-7441\.app\.github\.dev(\/|\/login\?token=[A-Za-z0-9_-]+)?$/
const linkUrl = (url?: string | null) =>
  url?.startsWith('https://github.com/') || url?.startsWith('https://claude.ai/') || (url && PREVIEW_LINK.test(url)) ? url : null

function GitHubLink({ url, children }: { url?: string | null; children: string }) {
  const href = linkUrl(url)
  return href ? (
    <a href={href} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  ) : null
}

/** Preview of a plan ticket's branch in a Codespace. The login link holds a secret: it is only ever an href. */
function PreviewPanel({ ticket }: { ticket: Ticket }) {
  const id = ticket.id as number
  const [pv, setPv] = useState<PreviewStatus | null>(
    ticket.preview_status
      ? { status: ticket.preview_status, url: ticket.preview_url ?? null, login_url: null, commit: ticket.preview_commit ?? null, tests: ticket.preview_tests ?? null }
      : null,
  )
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const seq = useRef(0)
  const status = pv?.status ?? null

  /** Fetches the status; a reply older than the latest action (or a cleaned-up effect) is dropped. */
  const fetchStatus = (isCancelled: () => boolean) => {
    const mine = seq.current
    return api.previewStatus(id).then(
      (p) => {
        if (!isCancelled() && mine === seq.current) setPv(p)
      },
      () => undefined,
    )
  }

  useEffect(() => {
    if (!ticket.preview_status) return
    let cancelled = false
    void fetchStatus(() => cancelled)
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, ticket.preview_status])

  useEffect(() => {
    if (status !== 'starting') return
    let cancelled = false
    const every = setInterval(() => void fetchStatus(() => cancelled), 5000)
    return () => {
      cancelled = true
      clearInterval(every)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, status])

  const act = async (call: () => Promise<Ticket>) => {
    setBusy(true)
    setError(null)
    seq.current += 1
    try {
      const t = await call()
      seq.current += 1
      setPv({ status: t.preview_status ?? null, url: t.preview_url ?? null, login_url: null, commit: t.preview_commit ?? null, tests: t.preview_tests ?? null })
      if (t.preview_status === 'ready') await fetchStatus(() => false)
    } catch (err) {
      setError(message(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="tk-state" data-testid="tk-preview">
      {status === 'starting' && <p>Preview starting…</p>}
      {status === 'ready' && (
        <>
          <GitHubLink url={pv?.login_url ?? pv?.url}>Open preview</GitHubLink>
          {pv?.commit && <p>Commit {pv.commit}</p>}
          {pv?.tests && <p>Tests: {pv.tests}</p>}
        </>
      )}
      {status === 'failed' && <p>Preview failed: {pv?.tests || 'no reason was given'}</p>}
      {status === 'stopped' && <p>Preview stopped</p>}
      {error && <div className="tk-error">{error}</div>}
      {(status === 'starting' || status === 'ready') && (
        <button type="button" disabled={busy} onClick={() => void act(() => api.stopPreview(id))}>
          Stop preview
        </button>
      )}
      {status !== 'starting' && status !== 'ready' && (
        <button type="button" disabled={busy} onClick={() => void act(() => api.previewTicket(id))}>
          Preview
        </button>
      )}
    </div>
  )
}

function Changes({ before, after }: { before: TicketRevision; after: TicketRevision }) {
  const rows = lineDiff(`${before.title}\n\n${before.body}`, `${after.title}\n\n${after.body}`)
  return (
    <div className="pp-diff" role="table" aria-label="Changes">
      <div className="pp-diff-head">Revision {before.n}</div>
      <div className="pp-diff-head">Revision {after.n}</div>
      {rows.map((r, k) => (
        <div key={k} className="pp-diff-row" role="row">
          <pre className={`pp-diff-cell${r.kind === 'del' ? ' pp-del' : ''}${r.left === null ? ' pp-gap' : ''}`}>{r.left ?? ''}</pre>
          <pre className={`pp-diff-cell${r.kind === 'add' ? ' pp-add' : ''}${r.right === null ? ' pp-gap' : ''}`}>{r.right ?? ''}</pre>
        </div>
      ))}
    </div>
  )
}

function Revisions({ revisions }: { revisions: TicketRevision[] }) {
  const [picked, setPicked] = useState<number | null>(null)
  const [diff, setDiff] = useState(false)
  const at = revisions.findIndex((r) => r.n === picked)
  const shown = at >= 0 ? revisions[at] : null
  return (
    <section className="tk-revisions">
      <h4>Revisions</h4>
      <div className="tk-rev-list">
        {revisions.map((r) => (
          <button
            key={r.n}
            type="button"
            className={`tk-row${r.n === picked ? ' tk-row-on' : ''}`}
            onClick={() => {
              setPicked(r.n === picked ? null : r.n)
              setDiff(false)
            }}
          >
            Revision {r.n} · {r.author} · {when(r.at)}
          </button>
        ))}
      </div>
      {shown && (
        <div aria-label="Revision text" role="group">
          <h5>{shown.title}</h5>
          {at > 0 && (
            <button type="button" aria-pressed={diff} onClick={() => setDiff(!diff)}>
              changes
            </button>
          )}
          {diff && at > 0 ? <Changes before={revisions[at - 1]} after={shown} /> : <Markdown text={shown.body} />}
        </div>
      )}
    </section>
  )
}

type Mode = 'view' | 'edit' | 'return' | 'dismiss' | 'approve'

/** The stage line of a plan ticket: where it stands, and the branch once there is one. */
const stageLabel = (t: Ticket) => {
  if (t.status === 'approved') return 'Approved'
  if (t.status === 'building') return 'Building'
  if (t.status === 'launch_unknown') return 'Launch unknown'
  return t.stage === 'plan' ? 'Plan' : 'Design'
}

/** Shows what approving commits, fetched fresh; approves the revision the owner read in the detail pane. */
function ApproveDialog({ ticket, onClose, onApproved }: { ticket: Ticket; onClose: () => void; onApproved: (t: Ticket) => void }) {
  const id = ticket.id as number
  const shown = ticket.revisions?.at(-1)?.n
  const [approval, setApproval] = useState<TicketApproval | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let stale = false
    api.ticketApproval(id).then(
      (a) => !stale && setApproval(a),
      (err: unknown) => !stale && setError(apiMessage(err)),
    )
    return () => {
      stale = true
    }
  }, [id])

  const changed = approval !== null && approval.revision !== shown
  const approve = async () => {
    if (!approval || changed || shown === undefined) return
    setBusy(true)
    setError(null)
    try {
      onApproved(await api.approveTicket(id, shown))
    } catch (err) {
      setError(apiMessage(err))
      void useTickets.getState().refresh()
    } finally {
      setBusy(false)
    }
  }

  const label = `Approve ${approval?.stage ?? ticket.stage ?? 'design'}`
  return (
    <div className="hid-overlay">
      <div className="hid-dialog" role="dialog" aria-modal="true" aria-label={label}>
        <div className="hid-head">{label}</div>
        {approval && (
          <div>
            Commits revision {approval.revision} to <code>{approval.path}</code> on <code>{approval.branch}</code> (a <code>-2</code> suffix is
            added if that branch already exists).
          </div>
        )}
        {changed && <div className="tk-error">This ticket changed since you opened it. Go back and reopen it.</div>}
        {error && <div className="tk-error">{error}</div>}
        <div className="hid-actions">
          <button type="button" disabled={busy || !approval || changed} onClick={() => void approve()}>
            Approve
          </button>
          <button type="button" className="pp-quiet" onClick={onClose}>
            Cancel
          </button>
        </div>
      </div>
    </div>
  )
}

function TicketView({
  ticket,
  onChanged,
  onSend,
  onBuild,
}: {
  ticket: Ticket
  onChanged: (t: Ticket) => void
  onSend: () => void
  onBuild: (via: BuildVia) => void
}) {
  const [mode, setMode] = useState<Mode>('view')
  const [title, setTitle] = useState(ticket.title ?? '')
  const [body, setBody] = useState(ticket.body ?? '')
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const go = (m: Mode) => {
    setMode(m)
    setError(null)
    setText('')
    setTitle(ticket.title ?? '')
    setBody(ticket.body ?? '')
  }
  const run = async (action: () => Promise<Ticket>) => {
    setBusy(true)
    setError(null)
    try {
      const next = await action()
      setMode('view')
      setText('')
      onChanged(next)
    } catch (err) {
      setError(message(err))
    } finally {
      setBusy(false)
    }
  }

  const last = ticket.returns?.at(-1)
  const isPlan = ticket.kind === 'plan'
  const working = isPlan && (ticket.status === 'committing' || ticket.status === 'launching')
  const id = ticket.id as number
  return (
    <article className="tk-ticket">
      <h3>
        #{ticket.id} {ticket.title}
      </h3>
      <div className="tk-meta">
        {[
          ticket.kind,
          ticket.status,
          ticket.workflow,
          ticket.run_id && `run ${ticket.run_id}`,
          ticket.filed_by && `filed by ${ticket.filed_by}`,
          ticket.filed_at && when(ticket.filed_at),
        ]
          .filter(Boolean)
          .join(' · ')}
      </div>
      {isPlan && (
        <div className="tk-meta" data-testid="tk-stage">
          {[stageLabel(ticket), ticket.branch].filter(Boolean).join(' · ')}
        </div>
      )}
      {working && <div className="tk-meta">Working…</div>}
      {isPlan && ticket.status === 'building' && (
        <div className="tk-state">
          <GitHubLink url={ticket.session_url}>Build session</GitHubLink>
          <GitHubLink url={ticket.pr}>Pull request on GitHub</GitHubLink>
        </div>
      )}
      {isPlan && !working && ticket.pr && !ticket.pr_closed_unmerged && ticket.status !== 'merged' && <PreviewPanel ticket={ticket} />}
      {isPlan && ticket.status === 'launch_unknown' && (
        <div className="tk-state">
          {ticket.launch_error && <p>{ticket.launch_error}</p>}
          <p>The session may have started: check claude.ai/code before starting again.</p>
        </div>
      )}

      {ticket.status === 'returned' && (
        <div className="tk-state">
          <p>Sent back to the operator, waiting for the operator to revise it.</p>
          {last && <Markdown text={last.notes} />}
        </div>
      )}
      {ticket.status === 'sent' && (
        <div className="tk-state">
          <GitHubLink url={ticket.issue}>Issue on GitHub</GitHubLink>
          <GitHubLink url={ticket.pr}>Pull request on GitHub</GitHubLink>
          {ticket.pr_closed_unmerged && <p>the pull request was closed without merging</p>}
        </div>
      )}
      {ticket.status === 'merged' && (
        <div className="tk-state">
          <GitHubLink url={ticket.pr}>Pull request on GitHub</GitHubLink>
          <p>merged: pull and restart to use it</p>
        </div>
      )}
      {ticket.status === 'closed' && (
        <div className="tk-state">
          {ticket.dismissed ? <p>Dismissed: {ticket.dismissed}</p> : ticket.closed_by && <p>Closed by {ticket.closed_by}</p>}
        </div>
      )}

      {mode === 'edit' ? (
        <div className="tk-form nokey">
          <label>
            Title
            <input value={title} maxLength={120} onChange={(e) => setTitle(e.target.value.replace(/[\r\n]/g, ' '))} />
          </label>
          <label>
            Body
            <textarea value={body} rows={10} maxLength={20_000} onChange={(e) => setBody(e.target.value)} />
          </label>
          <div aria-label="Preview" role="group">
            <Markdown text={body} />
          </div>
          <button type="button" disabled={busy || !title.trim() || !body.trim()} onClick={() => void run(() => api.editTicket(ticket.id as number, title, body))}>
            Save
          </button>
          <button type="button" onClick={() => go('view')}>
            Cancel
          </button>
        </div>
      ) : (
        <Markdown text={ticket.body ?? ''} />
      )}

      {mode === 'return' && (
        <div className="tk-form nokey">
          <label>
            Notes
            <textarea value={text} rows={4} maxLength={4_000} onChange={(e) => setText(e.target.value)} />
          </label>
          <button type="button" disabled={busy || !text.trim()} onClick={() => void run(() => api.returnTicket(ticket.id as number, text))}>
            Send
          </button>
          <button type="button" onClick={() => go('view')}>
            Cancel
          </button>
        </div>
      )}
      {mode === 'dismiss' && (
        <div className="tk-form nokey">
          <label>
            Reason
            <input value={text} maxLength={500} onChange={(e) => setText(e.target.value.replace(/[\r\n]/g, ' '))} />
          </label>
          <button type="button" disabled={busy || !text.trim()} onClick={() => void run(() => api.dismissTicket(ticket.id as number, text))}>
            Confirm dismiss
          </button>
          <button type="button" onClick={() => go('view')}>
            Cancel
          </button>
        </div>
      )}

      {error && <div className="tk-error">{error}</div>}

      {mode === 'approve' && (
        <ApproveDialog
          ticket={ticket}
          onClose={() => go('view')}
          onApproved={(t) => {
            setMode('view')
            onChanged(t)
          }}
        />
      )}

      {mode === 'view' && isPlan && !working && (
        <div className="tk-actions">
          {ticket.status === 'open' && (
            <>
              <button type="button" onClick={() => go('edit')}>
                Edit
              </button>
              <button type="button" onClick={() => go('return')}>
                Send back
              </button>
              <button type="button" onClick={() => go('approve')}>
                {ticket.stage === 'plan' ? 'Approve plan' : 'Approve design'}
              </button>
              {ticket.stage === 'plan' && (
                <button type="button" disabled={busy} onClick={() => void run(() => api.reopenDesign(id))}>
                  Reopen design
                </button>
              )}
            </>
          )}
          {ticket.status === 'approved' && (
            <>
              <button type="button" onClick={() => onBuild('auto')}>
                Start build
              </button>
              <button type="button" onClick={() => go('edit')}>
                Edit
              </button>
              <button type="button" disabled={busy} onClick={() => void run(() => api.reopenDesign(id))}>
                Reopen design
              </button>
            </>
          )}
          {ticket.status === 'building' && (
            <button type="button" onClick={() => onBuild('auto')}>
              Start build
            </button>
          )}
          {ticket.status === 'launch_unknown' && (
            <button type="button" onClick={() => onBuild('actions')}>
              Start via Actions
            </button>
          )}
          {(ticket.status === 'open' || ticket.status === 'returned' || ticket.status === 'approved' || ticket.status === 'building' || ticket.status === 'launch_unknown') && (
            <button type="button" onClick={() => go('dismiss')}>
              Dismiss
            </button>
          )}
        </div>
      )}

      {mode === 'view' && !isPlan && (ticket.status === 'open' || ticket.status === 'returned' || ticket.status === 'sent') && (
        <div className="tk-actions">
          {ticket.status === 'open' && (
            <>
              <button type="button" onClick={() => go('edit')}>
                Edit
              </button>
              <button type="button" onClick={() => go('return')}>
                Send back
              </button>
              <button type="button" onClick={onSend}>
                Send to Claude
              </button>
            </>
          )}
          <button type="button" onClick={() => go('dismiss')}>
            Dismiss
          </button>
        </div>
      )}

      {ticket.revisions && ticket.revisions.length > 0 && <Revisions key={ticket.id} revisions={ticket.revisions} />}
    </article>
  )
}

/** Starts the build of an approved plan: the auth switch as Send has it, and the route the server will take. */
function BuildDialog({ ticket, via, onClose, onStarted }: { ticket: Ticket; via: BuildVia; onClose: () => void; onStarted: (t: Ticket) => void }) {
  const id = ticket.id as number
  const [auth, setAuth] = useState<TicketAuth>('subscription')
  const picked = useRef(false)
  const [routine, setRoutine] = useState<RoutineStatus | null>(null)
  const [target, setTarget] = useState<'auto' | 'codespace'>(via === 'codespace' ? 'codespace' : 'auto')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api.github().then(
      (g) => !picked.current && setAuth(g.default_auth),
      () => undefined,
    )
    api.routineStatus().then(setRoutine, (err: unknown) => setError(apiMessage(err)))
  }, [])

  const pick = (next: TicketAuth) => {
    picked.current = true
    setAuth(next)
  }

  const start = async () => {
    setBusy(true)
    setError(null)
    try {
      onStarted(await api.buildTicket(id, auth, via === 'actions' ? via : target))
    } catch (err) {
      setError(apiMessage(err))
      void useTickets.getState().refresh()
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="hid-overlay">
      <div className="hid-dialog" role="dialog" aria-modal="true" aria-label="Start build">
        <div className="hid-head">Start build</div>
        <fieldset className="tg-field">
          <legend>Run Claude with</legend>
          <label>
            <input type="radio" name="build-auth" disabled={busy} checked={auth === 'subscription'} onChange={() => pick('subscription')} />
            Subscription
          </label>
          <label>
            <input type="radio" name="build-auth" disabled={busy} checked={auth === 'api'} onChange={() => pick('api')} />
            API key
          </label>
        </fieldset>
        {via !== 'actions' && (
          <fieldset className="tg-field">
            <legend>Run on</legend>
            <label>
              <input type="radio" name="build-route" disabled={busy} checked={target === 'auto'} onChange={() => setTarget('auto')} />
              Automatic
            </label>
            <label>
              <input type="radio" name="build-route" disabled={busy} checked={target === 'codespace'} onChange={() => setTarget('codespace')} />
              Codespace
            </label>
          </fieldset>
        )}
        {target === 'codespace' && via !== 'actions' && <div>Route: Codespace (draws on your subscription allowance and GitHub Codespaces hours)</div>}
        {routine && !(target === 'codespace' && via !== 'actions') && <div>Route: {via === 'auto' && routine.configured ? 'claude.ai/code routine' : 'GitHub Actions'}</div>}
        {error && <div className="tk-error">{error}</div>}
        <div className="hid-actions">
          <button type="button" disabled={busy || !routine} onClick={() => void start()}>
            Start
          </button>
          <button type="button" className="pp-quiet" onClick={onClose}>
            Cancel
          </button>
        </div>
      </div>
    </div>
  )
}

/** Shows exactly what Send would post and the auth it goes with; sends the revision the owner saw. */
function SendDialog({ ticket, onClose, onSent }: { ticket: Ticket; onClose: () => void; onSent: (t: Ticket) => void }) {
  const id = ticket.id as number
  const [github, setGithub] = useState<GitHubStatus | null>(null)
  const [auth, setAuth] = useState<TicketAuth>('subscription')
  const [out, setOut] = useState<TicketOutgoing | null>(null)
  const [reload, setReload] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [setup, setSetup] = useState(false)
  const configured = github?.configured ?? false

  useEffect(() => {
    api.github().then(
      (g) => (setGithub(g), setAuth(g.default_auth)),
      (err: unknown) => setError(apiMessage(err)),
    )
  }, [])

  useEffect(() => {
    if (!configured) return
    let stale = false
    api.outgoingTicket(id, auth).then(
      (o) => !stale && setOut(o),
      (err: unknown) => !stale && setError(apiMessage(err)),
    )
    return () => {
      stale = true
    }
  }, [id, auth, configured, reload])

  // the text on screen belongs to the other switch position: drop it until the new one arrives
  const flip = (next: TicketAuth) => {
    setOut(null)
    setAuth(next)
  }

  const send = async () => {
    if (!out) return
    setBusy(true)
    setError(null)
    try {
      onSent(await api.sendTicket(id, auth, out.revision))
    } catch (err) {
      setError(apiMessage(err))
      // a stale revision: show what the ticket says now; the owner confirms again
      if (err instanceof ApiError && err.status === 409) {
        setOut(null)
        setReload((n) => n + 1)
      }
    } finally {
      setBusy(false)
    }
  }

  if (setup) return <GitHubDialog onClose={onClose} />

  return (
    <div className="hid-overlay">
      <div className="hid-dialog modal-wide" role="dialog" aria-modal="true" aria-label="Send to Claude">
        <div className="hid-head">Send to Claude</div>
        {github && !configured && (
          <>
            <div>GitHub is not set up. Add a token and the repository before sending.</div>
            <div className="hid-actions">
              <button type="button" onClick={() => setSetup(true)}>
                Set up GitHub
              </button>
            </div>
          </>
        )}
        {configured && (
          <div className="modal-split">
            <div className="modal-col">
              <fieldset className="tg-field">
                <legend>Run Claude with</legend>
                <label>
                  <input type="radio" name="send-auth" disabled={busy} checked={auth === 'subscription'} onChange={() => flip('subscription')} />
                  Subscription
                </label>
                <label>
                  <input type="radio" name="send-auth" disabled={busy} checked={auth === 'api'} onChange={() => flip('api')} />
                  API key
                </label>
              </fieldset>
              <div>
                <code>main</code> must be protected on GitHub: pull requests only, with your review.
            </div>
            </div>
            {out && (
              <div className="tk-outgoing">
                <strong>{out.title}</strong>
                <div>
                  {out.labels.map((l) => (
                    <code key={l}>{l}</code>
                  ))}
                </div>
                <pre className="tk-outgoing-body">{out.body}</pre>
              </div>
            )}
          </div>
        )}
        {error && <div className="tk-error">{error}</div>}
        <div className="hid-actions">
          {configured && (
            <button type="button" disabled={busy || !out} onClick={() => void send()}>
              Send
            </button>
          )}
          <button type="button" className="pp-quiet" onClick={onClose}>
            Cancel
          </button>
        </div>
      </div>
    </div>
  )
}

function TicketsWindow({ onClose }: { onClose: () => void }) {
  const rows = useTickets((s) => s.rows)
  const error = useTickets((s) => s.error)
  const [selected, setSelected] = useState<number | null>(null)
  const [ticket, setTicket] = useState<Ticket | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [sending, setSending] = useState(false)
  const [building, setBuilding] = useState<BuildVia | null>(null)
  const rowStatus = rows.find((r) => r.id === selected)?.status
  const list = useMemo(() => ordered(rows), [rows])

  useEffect(() => void useTickets.getState().sync(), [])

  useEffect(() => {
    if (selected === null) return
    let stale = false
    api
      .ticket(selected)
      .then((t) => !stale && (setTicket(t), setFailed(null)))
      .catch((err: unknown) => !stale && setFailed(err instanceof Error ? err.message : String(err)))
    return () => {
      stale = true
    }
  }, [selected, rowStatus])

  const pick = (id: number) => {
    setTicket(null)
    setFailed(null)
    setSelected(id)
  }
  const back = () => {
    setSelected(null)
    setTicket(null)
    setFailed(null)
  }

  return (
    <>
      <FloatingWindow title="Tickets" onClose={onClose} className={`tk-win${selected !== null ? ' tk-selected' : ''}`}>
        {error && <div className="tk-error">Could not load tickets: {error}</div>}
        <div className="tk-split">
          <div className="tk-list">
            {list.length === 0 && !error && <div className="tk-empty">No tickets</div>}
            {list.map((r) =>
              r.unreadable || r.id === null ? (
                <div key={r.file} className="tk-row tk-unreadable">
                  {r.file} · unreadable
                </div>
              ) : (
                <button
                  key={r.id}
                  type="button"
                  className={`tk-row${r.id === selected ? ' tk-row-on' : ''}`}
                  onClick={() => pick(r.id as number)}
                >
                  <span className="tk-row-title">
                    #{r.id} {r.title}
                  </span>
                  <span className="tk-row-meta">
                    {[r.kind, r.workflow, when(r.filed_at), r.status].filter(Boolean).join(' · ')}
                  </span>
                </button>
              ),
            )}
          </div>
          {selected !== null && (
            <div className="tk-detail">
              <button type="button" className="tk-back" onClick={back}>
                Back
              </button>
              {failed && <div className="tk-error">Could not load the ticket: {failed}</div>}
              {ticket && (
                <TicketView
                  key={`${ticket.id}-${ticket.status}-${ticket.revisions?.length ?? 0}`}
                  ticket={ticket}
                  onSend={() => setSending(true)}
                  onBuild={setBuilding}
                  onChanged={(t) => {
                    setTicket(t)
                    void useTickets.getState().refresh()
                  }}
                />
              )}
            </div>
          )}
        </div>
      </FloatingWindow>
      {sending && ticket && (
        <SendDialog
          ticket={ticket}
          onClose={() => setSending(false)}
          onSent={(t) => {
            setSending(false)
            setTicket(t)
            void useTickets.getState().refresh()
          }}
        />
      )}
      {building && ticket && (
        <BuildDialog
          ticket={ticket}
          via={building}
          onClose={() => setBuilding(null)}
          onStarted={(t) => {
            setBuilding(null)
            setTicket(t)
            void useTickets.getState().refresh()
          }}
        />
      )}
    </>
  )
}

/** Top bar button counting the open tickets (polled); opens the read-only window. */
export default function TicketsBadge() {
  const count = useTickets((s) => s.rows.filter(isOpen).length)
  const refresh = useTickets((s) => s.refresh)
  const open = useWindows((s) => s.ticketsOpen)
  const setOpen = useWindows((s) => s.setTicketsOpen)

  useEffect(() => {
    void refresh()
    const every = setInterval(() => void refresh(), POLL_MS)
    return () => clearInterval(every)
  }, [refresh])

  return (
    <>
      <button type="button" onClick={() => setOpen(true)} aria-haspopup="dialog">
        Tickets {count}
      </button>
      {open && <TicketsWindow onClose={() => setOpen(false)} />}
    </>
  )
}
