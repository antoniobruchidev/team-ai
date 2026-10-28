import { useEffect, useMemo, useState } from 'react'
import { ApiError, api } from '../api/client'
import { useTickets } from '../store/tickets'
import { useWindows } from '../store/windows'
import type { Ticket, TicketRevision, TicketRow } from '../types'
import FloatingWindow from './FloatingWindow'
import { lineDiff } from './lineDiff'
import Markdown from './Markdown'

const POLL_MS = 15_000

const isOpen = (r: TicketRow) => r.status === 'open'
const when = (iso?: string) => {
  if (!iso) return ''
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString()
}

/** Open tickets first; the server already sends newest first, and the sort keeps that order. */
function ordered(rows: TicketRow[]): TicketRow[] {
  return [...rows.filter(isOpen), ...rows.filter((r) => !isOpen(r))]
}

const message = (err: unknown) => {
  if (err instanceof ApiError && Array.isArray(err.detail)) {
    return err.detail.map((d) => (d && typeof d === 'object' && 'msg' in d ? String(d.msg) : String(d))).join('; ')
  }
  return err instanceof Error ? err.message : String(err)
}

/** Only links to GitHub are shown as links; anything else the file holds stays out of the page. */
const githubUrl = (url?: string | null) => (url?.startsWith('https://github.com/') ? url : null)

function GitHubLink({ url, children }: { url?: string | null; children: string }) {
  const href = githubUrl(url)
  return href ? (
    <a href={href} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  ) : null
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

type Mode = 'view' | 'edit' | 'return' | 'dismiss'

function TicketView({
  ticket,
  onChanged,
  onSend,
}: {
  ticket: Ticket
  onChanged: (t: Ticket) => void
  onSend?: (t: Ticket) => void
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

      {ticket.status === 'returned' && (
        <div className="tk-state">
          <p>Sent back to the operator, waiting for the operator to revise it.</p>
          {last && <Markdown text={last.notes} />}
        </div>
      )}
      {ticket.status === 'sent' && (
        <div className="tk-state">
          <GitHubLink url={ticket.issue}>Issue on GitHub</GitHubLink>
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

      {mode === 'view' && (ticket.status === 'open' || ticket.status === 'returned') && (
        <div className="tk-actions">
          {ticket.status === 'open' && (
            <>
              <button type="button" onClick={() => go('edit')}>
                Edit
              </button>
              <button type="button" onClick={() => go('return')}>
                Send back
              </button>
              <button type="button" disabled={!onSend} onClick={() => onSend?.(ticket)}>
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

function TicketsWindow({ onClose, onSend }: { onClose: () => void; onSend?: (t: Ticket) => void }) {
  const rows = useTickets((s) => s.rows)
  const error = useTickets((s) => s.error)
  const [selected, setSelected] = useState<number | null>(null)
  const [ticket, setTicket] = useState<Ticket | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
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
  }, [selected])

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
                onSend={onSend}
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
