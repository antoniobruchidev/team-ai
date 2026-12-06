import { ApiError } from './api';

// Shape copied from the web app's `TicketRow` and `Ticket` (frontend/src/types.ts), reduced to the
// fields this screen reads. Every field is text an agent wrote: it is shown, never acted on.
export interface Ticket {
  id: number | null;
  file: string;
  status: string;
  unreadable?: true;
  title?: string;
  kind?: string;
  workflow?: string;
  filed_at?: string;
  body?: string;
}

/** The desktop's `isOpen`: only the state `open` waits for the owner. */
const isOpen = (t: Ticket): boolean => t.status === 'open' && t.id !== null && !t.unreadable;

/** The tickets the desktop shows as open, newest (highest number) first. */
export function openTickets(list: Ticket[]): Ticket[] {
  if (!Array.isArray(list)) return [];
  return list.filter(isOpen).sort((a, b) => (b.id as number) - (a.id as number));
}

/** What the phone may do with a ticket: dismiss it or return it, and only while it is open. */
export function actions(t: Ticket | null): { dismiss: boolean; return: boolean } {
  const can = !!t && isOpen(t);
  return { dismiss: can, return: can };
}

/** `#4 title` on one line. */
export function ticketTitle(t: Ticket): string {
  const title = (t.title ?? '').replace(/\s+/g, ' ').trim();
  return `#${t.id} ${title || '(no title)'}`;
}

export function meta(t: Ticket): string {
  return [t.kind, t.workflow].filter(Boolean).join(' · ');
}

/** The server takes 1 to 4000 characters of notes (REASON/NOTES limits in backend/app/store/tickets.py). */
export const NOTES_MAX = 4000;

/** The note to send as typed, or null while it is blank or too long. */
export function noteText(text: string): string | null {
  return text.trim() && text.length <= NOTES_MAX ? text : null;
}

/** The server needs a one-line reason to dismiss (1 to 500 characters); the phone sends this one. */
export const dismissReason = 'Dismissed on the phone';

/** The server's message as is; anything that never reached it is a network failure. */
export function refusalText(error: unknown): string {
  return error instanceof ApiError ? error.message : 'Cannot reach TeamAI';
}

/** What the Return sheet does after a send: it closes and forgets the note only once the send worked;
 * after a failure it stays open with the text, so up to 4000 typed characters are not lost. */
export function sheetAfter(sent: boolean, note: string): { open: boolean; note: string } {
  return sent ? { open: false, note: '' } : { open: true, note };
}

export const CLOSED_NOTE = 'This ticket is no longer open';

/** The line for a detail whose ticket is not in the polled list of open tickets (`row` is null). */
export function closedNote(row: Ticket | null): string {
  return row ? '' : CLOSED_NOTE;
}

/** The open list without the ids just dismissed or returned here: a load that was already in flight
 * may still carry them. An id is forgotten once the server's list no longer has it. */
export function settleRemoved(list: Ticket[], removed: ReadonlySet<number>): { list: Ticket[]; removed: Set<number> } {
  if (removed.size === 0) return { list, removed: new Set() };
  const listed = new Set(list.map((t) => t.id));
  return {
    list: list.filter((t) => t.id === null || !removed.has(t.id)),
    removed: new Set([...removed].filter((id) => listed.has(id))),
  };
}
