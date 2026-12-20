type StepState = 'running' | 'done' | 'failed' | 'refused';

/** One question with its choices, which the agent asked in a message and doesn't wait on. */
export interface Ask {
  title: string;
  options: string[];
}

/** One thing in the conversation, as TeamAI sends it in a list; `at` is seconds since 1970. */
export type Entry =
  | { id: string; kind: 'owner' | 'event' | 'say' | 'note'; at: number; text: string; ask?: Ask }
  | { id: string; kind: 'question'; at: number; text: string; /** `''` while the question is open. */ answer: string }
  | { id: string; kind: 'step'; at: number; title: string; state: StepState };

/** What the phone holds of one conversation. Once `loaded`, an unavailable one with epoch 0 is no
 * conversation at all (stopped, or not begun yet), and one with any other epoch can't be read. */
export interface Talk {
  epoch: number;
  available: boolean;
  /** Oldest first, each id once. */
  entries: Entry[];
  /** TeamAI has entries older than these. */
  more: boolean;
  /** The oldest entries are gone from TeamAI too. */
  trimmed: boolean;
  /** A first page has arrived. */
  loaded: boolean;
}

export const emptyTalk: Talk = { epoch: 0, available: false, entries: [], more: false, trimmed: false, loaded: false };

const ID_MAX = 128;
const STATES: readonly unknown[] = ['running', 'done', 'failed', 'refused'] satisfies StepState[];

const isObject = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null;

function readAsk(raw: unknown): Ask | null {
  if (!isObject(raw) || typeof raw.title !== 'string' || raw.title === '' || !Array.isArray(raw.options)) return null;
  const options: unknown[] = raw.options;
  const fit = options.length > 0 && options.every((o) => typeof o === 'string' && o !== '');
  return fit ? { title: raw.title, options: options as string[] } : null;
}

/** The entry with only its known fields, or null if it doesn't fit. */
function readEntry(raw: unknown): Entry | null {
  if (!isObject(raw)) return null;
  const { id, kind, at, text, title, state, answer } = raw;
  if (typeof id !== 'string' || id === '' || id.length > ID_MAX || typeof at !== 'number' || !Number.isFinite(at)) return null;
  if (kind === 'step') {
    return typeof title === 'string' && STATES.includes(state) ? { id, kind, at, title, state: state as StepState } : null;
  }
  if (typeof text !== 'string') return null;
  if (kind === 'question') return typeof answer === 'string' ? { id, kind, at, text, answer } : null;
  const ask = kind === 'say' ? readAsk(raw.ask) : null;
  if (kind === 'say' && ask) return { id, kind, at, text, ask };
  return kind === 'owner' || kind === 'event' || kind === 'say' || kind === 'note' ? { id, kind, at, text } : null;
}

/** The entries that fit, by id: the last one of an id counts, at the place of the first. */
function readEntries(raw: unknown[]): Map<string, Entry> {
  const found = new Map<string, Entry>();
  for (const one of raw) {
    const entry = readEntry(one);
    if (entry) found.set(entry.id, entry);
  }
  return found;
}

/** Both come from `readEntry`, so the same kind has the same fields in the same order. */
const same = (a: Entry, b: Entry) => JSON.stringify(a) === JSON.stringify(b);

function put(talk: Talk, news: Map<string, Entry>): Talk {
  let changed = false;
  const entries = talk.entries.map((old) => {
    const entry = news.get(old.id);
    if (!entry) return old;
    news.delete(old.id);
    if (same(old, entry)) return old;
    changed = true;
    return entry;
  });
  // An entry from before the oldest one held comes with its older page; here it would land at the end.
  const oldest = entries[0];
  if (talk.more && oldest) {
    for (const entry of news.values()) if (entry.at > 0 && entry.at < oldest.at) news.delete(entry.id);
  }
  return changed || news.size > 0 ? { ...talk, entries: [...entries, ...news.values()] } : talk;
}

function older(talk: Talk, page: Map<string, Entry>, more: boolean, trimmed: boolean): Talk {
  // An id also held keeps what is held, which is newer, at its place in the page.
  const rest = talk.entries.filter((held) => {
    if (!page.has(held.id)) return true;
    page.set(held.id, held);
    return false;
  });
  const entries = [...page.values(), ...rest];
  if (more === talk.more && trimmed === talk.trimmed && entries.every((e, i) => e === talk.entries[i])) return talk;
  return { ...talk, entries, more, trimmed };
}

/** The list of a `start` that says TeamAI has more than it sends, in the conversation already held: what is
 * held before its oldest entry stays, so a reader far back keeps their place over a reconnect. Null when it
 * doesn't join on (over 100 entries came meanwhile). */
function joined(talk: Talk, page: Map<string, Entry>): Entry[] | null {
  const [oldest] = page.values();
  const at = oldest ? talk.entries.findIndex((held) => held.id === oldest.id && held.at === oldest.at) : -1;
  if (at < 0) return null;
  for (const held of talk.entries.slice(at)) {
    const entry = page.get(held.id);
    if (entry && same(held, entry)) page.set(held.id, held); // the same object: nothing to draw again
  }
  return [...talk.entries.slice(0, at).filter((held) => !page.has(held.id)), ...page.values()];
}

/** The conversation after one frame of the socket; the same object when the frame changes nothing. A
 * `start` always gives a new one, and ends an older page under way: TeamAI may never answer it. */
export function applyFrame(talk: Talk, frame: unknown): Talk {
  if (!isObject(frame)) return talk;
  const { type, epoch, available, entries, more, trimmed, before } = frame;
  if (typeof epoch !== 'number' || !Number.isInteger(epoch) || epoch < 0 || !Array.isArray(entries)) return talk;
  const current = talk.loaded && talk.available && epoch === talk.epoch;
  if (type === 'put') return current ? put(talk, readEntries(entries)) : talk;
  if (typeof more !== 'boolean' || typeof trimmed !== 'boolean') return talk;
  if (type === 'start' && typeof available === 'boolean') {
    const page = readEntries(entries);
    const kept = current && available && more ? joined(talk, page) : null;
    if (kept) return { ...talk, entries: kept };
    return { epoch, available, entries: [...page.values()], more, trimmed, loaded: true };
  }
  // An answer about an entry that is no longer the oldest would leave a gap.
  if (type === 'older' && current && typeof before === 'string' && before === talk.entries[0]?.id) {
    return older(talk, readEntries(entries), more, trimmed);
  }
  return talk;
}

/** The newest question the owner can answer with a button: open until they write something. */
export function openAsk(entries: Entry[]): (Ask & { id: string }) | null {
  for (let i = entries.length - 1; i >= 0; i--) {
    const entry = entries[i]!;
    if (entry.kind === 'owner') return null;
    if (entry.kind === 'say' && entry.ask) return { id: entry.id, ...entry.ask };
  }
  return null;
}

export type Row =
  | { type: 'entry'; key: string; entry: Entry }
  | { type: 'steps'; key: string; steps: Entry[] };

/** The rows on the screen, oldest first: steps with nothing between them share one, keyed by its first step. */
export function rowsOf(entries: Entry[]): Row[] {
  const rows: Row[] = [];
  for (const entry of entries) {
    if (entry.kind !== 'step') {
      rows.push({ type: 'entry', key: entry.id, entry });
      continue;
    }
    let row = rows[rows.length - 1];
    if (row?.type !== 'steps') {
      row = { type: 'steps', key: entry.id, steps: [] };
      rows.push(row);
    }
    row.steps.push(entry);
  }
  return rows;
}

const NAMED = 20;

/** The one line for a row of steps: the only step's title, or a count and the first titles. */
export function stepsLine(steps: Entry[]): string {
  const titles = steps.slice(0, NAMED).map((step) => (step.kind === 'step' ? step.title : '')).join(', ');
  return steps.length === 1 ? titles : `${steps.length} steps: ${titles}${steps.length > NAMED ? '…' : ''}`;
}

/** What stands in red after a row of steps: how many failed and how many were refused, or ''. */
export function troubleLine(steps: Entry[]): string {
  const said = (['failed', 'refused'] as const).flatMap((state) => {
    const n = steps.filter((step) => step.kind === 'step' && step.state === state).length;
    return n > 0 ? [`${n} ${state}`] : [];
  });
  return said.length > 0 ? `(${said.join(', ')})` : '';
}
