import { useEffect, useMemo, useState } from 'react'
import { api } from '../api/client'
import { useTickets } from '../store/tickets'
import { useWindows } from '../store/windows'
import type { Ticket, TicketRow } from '../types'
import FloatingWindow from './FloatingWindow'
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

function TicketView({ ticket }: { ticket: Ticket }) {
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
          ticket.closed_by && `closed by ${ticket.closed_by}`,
        ]
          .filter(Boolean)
          .join(' · ')}
      </div>
      <Markdown text={ticket.body ?? ''} />
    </article>
  )
}

function TicketsWindow({ onClose }: { onClose: () => void }) {
  const rows = useTickets((s) => s.rows)
  const error = useTickets((s) => s.error)
  const [selected, setSelected] = useState<number | null>(null)
  const [ticket, setTicket] = useState<Ticket | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const list = useMemo(() => ordered(rows), [rows])

  useEffect(() => void useTickets.getState().refresh(), [])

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
            {ticket && <TicketView ticket={ticket} />}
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
