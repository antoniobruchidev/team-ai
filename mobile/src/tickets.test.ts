import { ApiError } from './api';
import { actions, closedNote, dismissReason, meta, noteText, openTickets, refusalText, settleRemoved, sheetAfter, ticketTitle, type Ticket } from './tickets';

const t = (id: number | null, over: Partial<Ticket> = {}): Ticket => ({
  id,
  file: `${id}.md`,
  status: 'open',
  title: `Ticket ${id}`,
  kind: 'request',
  workflow: 'demo',
  ...over,
});

describe('openTickets', () => {
  it('keeps only the open ones, newest first', () => {
    const out = openTickets([t(1), t(3), t(2, { status: 'returned' }), t(4, { status: 'closed' }), t(5, { status: 'sent' })]);
    expect(out.map((r) => r.id)).toEqual([3, 1]);
  });

  it('leaves out unreadable files and rows without a number', () => {
    const out = openTickets([t(null), t(7, { status: 'unreadable', unreadable: true }), t(2)]);
    expect(out.map((r) => r.id)).toEqual([2]);
  });

  it('does not change the list it was given', () => {
    const list = [t(1), t(2)];
    openTickets(list);
    expect(list.map((r) => r.id)).toEqual([1, 2]);
  });

  it('shows an open plan ticket like any other, and not an approved one', () => {
    const out = openTickets([t(1, { kind: 'plan' }), t(2, { kind: 'plan', status: 'approved' })]);
    expect(out.map((r) => r.id)).toEqual([1]);
  });

  it('survives something that is not a list', () => {
    expect(openTickets(null as unknown as Ticket[])).toEqual([]);
  });
});

describe('actions', () => {
  it('offers Dismiss and Return on an open ticket', () => {
    expect(actions(t(1))).toEqual({ dismiss: true, return: true });
  });

  it('offers nothing on any other state, on a missing ticket or an unreadable one', () => {
    for (const status of ['returned', 'sent', 'merged', 'closed', 'approved', 'building', 'launch_unknown', 'sending']) {
      expect(actions(t(1, { status }))).toEqual({ dismiss: false, return: false });
    }
    expect(actions(null)).toEqual({ dismiss: false, return: false });
    expect(actions(t(null))).toEqual({ dismiss: false, return: false });
    expect(actions(t(2, { unreadable: true }))).toEqual({ dismiss: false, return: false });
  });
});

describe('ticketTitle', () => {
  it('puts the number before the title', () => {
    expect(ticketTitle(t(4, { title: 'Disk is full' }))).toBe('#4 Disk is full');
  });

  it('flattens line breaks and falls back when there is no title', () => {
    expect(ticketTitle(t(4, { title: 'one\ntwo\r\nthree' }))).toBe('#4 one two three');
    expect(ticketTitle(t(4, { title: '  ' }))).toBe('#4 (no title)');
    expect(ticketTitle(t(4, { title: undefined }))).toBe('#4 (no title)');
  });
});

describe('meta', () => {
  it('joins what is known', () => {
    expect(meta(t(1, { kind: 'problem', workflow: 'alpha' }))).toBe('problem · alpha');
    expect(meta(t(1, { kind: undefined, workflow: undefined }))).toBe('');
  });
});

describe('noteText', () => {
  it('is the note as typed when something is there', () => {
    expect(noteText('  please retry  ')).toBe('  please retry  ');
  });

  it('is null for a blank note or one over the 4000 the server takes', () => {
    expect(noteText('')).toBeNull();
    expect(noteText(' \n ')).toBeNull();
    expect(noteText('x'.repeat(4000))).not.toBeNull();
    expect(noteText('x'.repeat(4001))).toBeNull();
  });
});

describe('dismissReason', () => {
  it('is one line the server accepts', () => {
    expect(dismissReason).toBe('Dismissed on the phone');
    expect(dismissReason).not.toMatch(/[\r\n]/);
    expect(dismissReason.length).toBeLessThanOrEqual(500);
  });
});

describe('refusalText', () => {
  it('gives the server message as is, and a network failure otherwise', () => {
    expect(refusalText(new ApiError(409, null, 'ticket 3 is closed, not open'))).toBe('ticket 3 is closed, not open');
    expect(refusalText(new TypeError('Network request failed'))).toBe('Cannot reach TeamAI');
  });
  it('says a dismiss or return that timed out may have been applied', () => {
    const late = new ApiError(408, 'timeout', 'TeamAI did not answer in time');
    expect(refusalText(late, 'decision')).toBe('No answer from TeamAI: it may have been applied. Pull to refresh before trying again.');
    expect(refusalText(late)).toBe('TeamAI did not answer in time');
  });
});

describe('sheetAfter', () => {
  it('closes the sheet and clears the note once the ticket was returned', () => {
    expect(sheetAfter(true, 'try again')).toEqual({ open: false, note: '' });
  });

  it('keeps the sheet open with the typed note when the send failed', () => {
    expect(sheetAfter(false, 'x'.repeat(4000))).toEqual({ open: true, note: 'x'.repeat(4000) });
  });
});

describe('a ticket that left the polled list', () => {
  it('has no buttons and says it is no longer open', () => {
    // The screen passes the row from the polled list: null when the ticket is not in it.
    expect(actions(null)).toEqual({ dismiss: false, return: false });
    expect(closedNote(null)).toBe('This ticket is no longer open');
  });

  it('says nothing while the polled row is there', () => {
    expect(closedNote(t(1))).toBe('');
  });
});

describe('settleRemoved', () => {
  it('hides a ticket just dismissed that a slower load brought back', () => {
    const out = settleRemoved([t(3), t(1)], new Set([3]));
    expect(out.list.map((r) => r.id)).toEqual([1]);
    expect([...out.removed]).toEqual([3]);
  });

  it('forgets a removed id once the server no longer lists it, so a reopened ticket shows again', () => {
    const first = settleRemoved([t(1)], new Set([3]));
    expect([...first.removed]).toEqual([]);
    expect(settleRemoved([t(3), t(1)], first.removed).list.map((r) => r.id)).toEqual([3, 1]);
  });

  it('keeps the list as it is when nothing was removed', () => {
    const list = [t(2), t(1)];
    expect(settleRemoved(list, new Set()).list).toBe(list);
  });
});
