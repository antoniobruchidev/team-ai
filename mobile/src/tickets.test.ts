import { ApiError } from './api';
import { actions, dismissReason, meta, noteText, openTickets, refusalText, ticketTitle, type Ticket } from './tickets';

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
});
