/** A node of the picked workflow waiting for the owner, as `GET /api/workflows/{slug}/waits` lists it. */
export interface Wait {
  run_id: string;
  node_id: string;
  iteration: number | null;
  /** When it started waiting (seconds); the list is oldest first. */
  since: number;
  name: string;
  type: string;
  prompt: string;
  schema: Record<string, unknown> | null;
  display: { clip: unknown; html: unknown } | null;
}

/** One wait: the same node waits again at the next iteration under another key. */
export const waitKey = (w: Wait): string => `${w.run_id}:${w.node_id}:${w.iteration ?? ''}`;

export type CardKind = 'text' | 'json' | 'boolean' | 'picker' | 'display';

/** How the card asks for the answer; null for a schema the phone cannot answer (the card skips it). */
export function cardKind(w: Wait): CardKind | null {
  const s = w.schema;
  if (!s || typeof s !== 'object') return null;
  if ('x-choices' in s) return 'picker';
  if (w.type === 'display' && Array.isArray(s.enum)) return 'display';
  if (s.type === 'boolean') return 'boolean';
  if (s.type === 'object') return 'json';
  if (s.type === 'string' && s.enum === undefined) return 'text';
  return null;
}

export function kindLabel(w: Wait): 'Human input' | 'Picker' | 'Display' {
  if (w.type === 'picker') return 'Picker';
  if (w.type === 'display') return 'Display';
  return 'Human input';
}

/** A Picker's choices: the phone sends the `id`, never a value. */
export function choicesOf(w: Wait): { id: string; label: string; details: unknown }[] {
  const raw = w.schema?.['x-choices'];
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((c): c is Record<string, unknown> => !!c && typeof c === 'object')
    .map((c) => ({ id: String(c.id), label: typeof c.label === 'string' ? c.label : String(c.id), details: c.details ?? null }));
}

/** A Display's buttons: the labels of its schema's enum. */
export function buttonsOf(w: Wait): string[] {
  const e = w.schema?.enum;
  return Array.isArray(e) ? e.map(String) : [];
}

const straightDoubles = (text: string): string => text.replace(/[“”„]/g, '"');

/** Undoes the iPhone keyboard's smart punctuation, which a terminal would take literally. */
export const straightText = (text: string): string => straightDoubles(text).replace(/[‘’]/g, "'").replace(/—/g, '--');

/** JSON as typed; when that fails, with the iPhone keyboard's curly double quotes made straight. */
function readJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return JSON.parse(straightDoubles(text));
  }
}

export function parseJsonAnswer(text: string): { ok: true; value: unknown } | { ok: false; message: string } {
  let value: unknown;
  try {
    value = readJson(text);
  } catch {
    return { ok: false, message: "That isn't valid JSON." };
  }
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return { ok: false, message: "That isn't a JSON object." };
  return { ok: true, value };
}

export const stripText = (w: Wait): string => `${kindLabel(w)} waiting: ${w.name}`;

/** What an answer's HTTP status means: gone is "someone else answered it, or the run ended". */
export function answerOutcome(status: number): 'sent' | 'gone' | 'error' {
  if (status === 202) return 'sent';
  if (status === 409 || status === 404) return 'gone';
  return 'error';
}

/** A choice's details on one line. */
export function detailsText(details: unknown): string | null {
  if (details === null || details === undefined) return null;
  if (typeof details === 'string') return details;
  try {
    return JSON.stringify(details);
  } catch {
    return String(details);
  }
}
