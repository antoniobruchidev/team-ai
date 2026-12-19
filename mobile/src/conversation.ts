import { createStore } from 'zustand/vanilla';
import { applyFrame, emptyTalk, rowsOf, type Entry, type Row, type Talk } from './transcript';
import { connectTranscript } from './transcriptFeed';

/** What a pane holds of its conversation, and what the owner opened in it. */
export interface Conversation {
  talk: Talk;
  /** `talk`'s rows, newest first. A row nothing happened to is the same object after a frame. */
  rows: Row[];
  /** Rows that keep the key they had before older steps were put in front of theirs. */
  names: ReadonlyMap<string, string>;
  /** Counts the `start` frames. Each ends the requests under way, so an opened step asks again. */
  starts: number;
  /** The entry whose older page is under way, or brought nothing. */
  olderAsked: string | null;
  /** `dropped`: TeamAI no longer keeps them. */
  details: ReadonlyMap<string, { input: string; output: string; dropped: boolean }>;
  /** `row:<key>` for a list of steps, `step:<id>` for a step's details, `text:<id>` for all of a long text. */
  open: ReadonlySet<string>;
  /** The code the feed ended with for good, or null. */
  ended: number | null;
}

const nothing: Conversation = {
  talk: emptyTalk,
  rows: [],
  names: new Map(),
  starts: 0,
  olderAsked: null,
  details: new Map(),
  open: new Set(),
  ended: null,
};

export const rowOpen = (key: string) => `row:${key}`;
export const stepOpen = (id: string) => `step:${id}`;
export const textOpen = (id: string) => `text:${id}`;

function sameRow(a: Row, b: Row): boolean {
  if (a.type === 'entry') return b.type === 'entry' && a.entry === b.entry;
  return b.type === 'steps' && a.steps.length === b.steps.length && a.steps.every((step, i) => step === b.steps[i]);
}

/** The state with a new `talk`, its rows made from it. */
function withTalk(c: Conversation, talk: Talk): Conversation {
  const rows = rowsOf(talk.entries);
  let names = c.names;
  // Older steps joined what was the oldest row: it stays that row, so the list doesn't jump.
  const oldest: Entry | undefined = c.talk.entries[0];
  if (oldest?.kind === 'step' && talk.entries[0]?.id !== oldest.id) {
    const row = rows.find((r) => r.type === 'steps' && r.steps.includes(oldest));
    const was = c.rows[c.rows.length - 1];
    if (row && was && row.key !== oldest.id) names = new Map(names).set(row.key, was.key);
  }
  const held = new Map(c.rows.map((row) => [row.key, row]));
  const shown = rows.map((row) => {
    const key = names.get(row.key) ?? row.key;
    const old = held.get(key);
    return old && sameRow(old, row) ? old : { ...row, key };
  });
  return { ...c, talk, names, rows: shown.reverse() };
}

/** The state after one frame of the socket; the same object when the frame changes nothing. */
function afterFrame(c: Conversation, frame: unknown): Conversation {
  if (typeof frame !== 'object' || frame === null) return c;
  const { type, epoch, id, input, output, dropped, before } = frame as Record<string, unknown>;
  if (type === 'step') {
    if (!c.talk.available || epoch !== c.talk.epoch) return c;
    if (typeof id !== 'string' || typeof input !== 'string' || typeof output !== 'string') return c;
    return { ...c, details: new Map(c.details).set(id, { input, output, dropped: dropped === true }) };
  }
  const talk = applyFrame(c.talk, frame);
  if (talk === c.talk) return c;
  if (type === 'start') {
    // Within one conversation the rows keep their keys and what was opened stays open; another one has
    // nothing to do with it.
    const from = talk.epoch === c.talk.epoch ? c : { ...nothing, ended: c.ended };
    return withTalk({ ...from, starts: c.starts + 1, olderAsked: null }, talk);
  }
  const next = withTalk(c, talk);
  // A page that brought nothing would be asked for again for ever.
  return type === 'older' && talk.entries[0]?.id !== before ? { ...next, olderAsked: null } : next;
}

/** Whether there is a conversation to show: `unknown` before TeamAI said, `none` when none has begun
 * yet, `broken` when there is one that can't be shown here. */
export type Readiness = 'unknown' | 'none' | 'broken' | 'ready';

export function readiness(c: Conversation): Readiness {
  if (c.ended !== null) return 'broken';
  if (!c.talk.loaded) return 'unknown';
  if (c.talk.available) return 'ready';
  return c.talk.epoch === 0 ? 'none' : 'broken';
}

/** One pane's conversation. It outlives its socket: `connect` again after an outage, and what was read
 * stays on the screen until TeamAI sends it anew. */
export function createConversation() {
  const store = createStore<Conversation>(() => nothing);
  let send: (message: object) => void = () => {};

  const toggle = (...marks: string[]) =>
    store.setState(({ open }) => {
      const next = new Set(open);
      const opening = !open.has(marks[0]!);
      for (const mark of marks) {
        if (opening) next.add(mark);
        else next.delete(mark);
      }
      return { open: next };
    });

  return {
    store,
    connect(target: { path: string; unlock?: boolean }, onClosed: (code: number) => void): () => void {
      store.setState({ ended: null });
      const feed = connectTranscript(target, {
        onFrame: (frame) => store.setState((c) => afterFrame(c, frame)),
        onClosed(code) {
          store.setState({ ended: code });
          onClosed(code);
        },
      });
      send = feed.send;
      return feed.close;
    },
    /** Asks for the page before the oldest entry, if there is one and it isn't on its way. A request the
     * socket couldn't take is made again after the next `start`. */
    askOlder(): void {
      const { talk, olderAsked } = store.getState();
      const oldest = talk.entries[0];
      if (!talk.available || !talk.more || !oldest || olderAsked !== null) return;
      store.setState({ olderAsked: oldest.id });
      send({ older: oldest.id, epoch: talk.epoch });
    },
    askDetails(id: string): void {
      send({ step: id, epoch: store.getState().talk.epoch });
    },
    /** Opens or closes a row of steps. A lone step has no list to show: its details open with it. */
    toggleRow(row: Row): void {
      if (row.type !== 'steps') return;
      const lone = row.steps.length === 1 ? [stepOpen(row.steps[0]!.id)] : [];
      toggle(rowOpen(row.key), ...lone);
    },
    toggleStep: (id: string) => toggle(stepOpen(id)),
    toggleText: (id: string) => toggle(textOpen(id)),
  };
}

export type ConversationHandle = ReturnType<typeof createConversation>;
