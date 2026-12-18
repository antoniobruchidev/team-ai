// What an agent handed the owner: files to look at and shell commands to run. Pure decisions only;
// the screens are app/files.tsx, app/file/[slug]/[id].tsx and app/shell/[id].tsx.

/** Copied from the web app's HandedFile (frontend/src/store/handed.ts). */
export interface HandedFile {
  id: string;
  title: string;
  path: string;
  kind: 'md' | 'text' | 'html' | 'image';
  size: number;
  handed_at: number;
}

/** Copied from the web app's shell store (frontend/src/store/shell.ts). */
export type HandoffState = 'waiting' | 'running' | 'exited' | 'cancelled' | 'closed' | 'expired';

/** A command an agent handed over. A device without the unlock gets `command`, `reason`, `cwd` and
 * `tail` as null, and `locked: true`. */
export interface Handoff {
  id: string;
  slug: string;
  command: string | null;
  reason: string | null;
  cwd: string | null;
  state: HandoffState;
  exit: number | null;
  created_at: number;
  tail?: string | null;
  locked?: boolean;
}

export type Item = {
  kind: 'file' | 'command';
  from: 'operator' | 'super';
  id: string;
  title: string;
  /** Seconds since the epoch: when it was handed. */
  at: number;
  /** A command's state; files have none. */
  state?: HandoffState;
};

export const LOCKED_TITLE = 'A command (unlock to see it)';

const isFile = (f: unknown): f is HandedFile =>
  !!f && typeof f === 'object' && typeof (f as HandedFile).id === 'string' && typeof (f as HandedFile).handed_at === 'number';

const isHandoff = (h: unknown): h is Handoff =>
  !!h && typeof h === 'object' && typeof (h as Handoff).id === 'string' && typeof (h as Handoff).created_at === 'number';

const list = <T>(v: unknown, ok: (x: unknown) => x is T): T[] => (Array.isArray(v) ? v.filter(ok) : []);

const fileItem = (from: Item['from']) => (f: HandedFile): Item => ({
  kind: 'file',
  from,
  id: f.id,
  title: typeof f.title === 'string' && f.title ? f.title : f.path,
  at: f.handed_at,
});

const commandItem = (from: Item['from']) => (h: Handoff): Item => ({
  kind: 'command',
  from,
  id: h.id,
  title: typeof h.command === 'string' && h.command ? h.command : LOCKED_TITLE,
  at: h.created_at,
  state: h.state,
});

/** The chosen workflow's and the super-operator's files and commands, newest first. */
export function merged(files: HandedFile[], commands: Handoff[], superFiles: HandedFile[], superCommands: Handoff[]): Item[] {
  return [
    ...list(files, isFile).map(fileItem('operator')),
    ...list(commands, isHandoff).map(commandItem('operator')),
    ...list(superFiles, isFile).map(fileItem('super')),
    ...list(superCommands, isHandoff).map(commandItem('super')),
  ].sort((a, b) => b.at - a.at);
}

const stripped = (h: Handoff): Handoff => ({ ...h, command: null, reason: null, cwd: null, tail: null, locked: true });

/** The commands as they may be shown: without their text once no unlock is held. */
export function visible(commands: Handoff[], held: boolean): Handoff[] {
  return held ? commands : commands.map(stripped);
}

/** A list read without the unlock (a timer tick, which must not keep the unlock alive) keeps the text an
 * earlier read with the unlock learnt, while an unlock is still held; the state is always the new one. */
export function keepKnown(next: Handoff[], prev: Handoff[], held: boolean): Handoff[] {
  if (!held) return next;
  return next.map((h) => {
    if (h.command !== null) return h;
    const known = prev.find((p) => p.id === h.id && p.command !== null);
    if (!known) return h;
    const { locked: _locked, ...rest } = h;
    return { ...rest, command: known.command, reason: known.reason, cwd: known.cwd, tail: h.tail ?? known.tail ?? null };
  });
}

export type KeyName = 'Enter' | 'Ctrl-C' | 'Tab' | 'Up' | 'Down' | 'Left' | 'Right';

/** The bytes for each key of the key row: what xterm (the web's terminal) sends in its normal mode. */
const KEYS: Record<KeyName, number[]> = {
  Enter: [13],
  'Ctrl-C': [3],
  Tab: [9],
  Up: [27, 91, 65],
  Down: [27, 91, 66],
  Right: [27, 91, 67],
  Left: [27, 91, 68],
};

export const KEY_ROW: KeyName[] = ['Enter', 'Ctrl-C', 'Tab', 'Up', 'Down', 'Left', 'Right'];

export const keyBytes = (name: KeyName): Uint8Array => Uint8Array.from(KEYS[name]);

/** UTF-8 bytes of typed text. */
export function utf8(text: string): Uint8Array {
  const out: number[] = [];
  for (const ch of text) {
    const c = ch.codePointAt(0)!;
    if (c < 0x80) out.push(c);
    else if (c < 0x800) out.push(0xc0 | (c >> 6), 0x80 | (c & 63));
    else if (c < 0x10000) out.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
    else out.push(0xf0 | (c >> 18), 0x80 | ((c >> 12) & 63), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
  }
  return Uint8Array.from(out);
}

export type Viewer = 'markdown' | 'text' | 'html' | 'image' | 'none';

const IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/webp', 'image/gif'];

/** How a file is shown: by its kind, and an image only with a raster type the server names. */
export function viewerFor(kind: HandedFile['kind'], mime: string | null): Viewer {
  switch (kind) {
    case 'md':
      return 'markdown';
    case 'text':
      return 'text';
    case 'html':
      return 'html';
    case 'image': {
      const type = (mime ?? '').split(';')[0].trim().toLowerCase();
      return IMAGE_TYPES.includes(type) ? 'image' : 'none';
    }
    default:
      return 'none';
  }
}

export const TEXT_MAX = 2 * 1024 * 1024;

/** The backend's cap on a handed file: FILE_MAX in backend/app/operator/handed.py. */
export const HANDED_FILE_MAX = 2 * 1024 * 1024;

/** The most bytes fetched for a file of this kind: text kinds are drawn only up to TEXT_MAX; an image
 * may be as large as the backend lets a handed file be. */
export const byteLimit = (kind: HandedFile['kind']): number => (kind === 'image' ? HANDED_FILE_MAX : TEXT_MAX);

/** Text kinds over 2 MB are not drawn on the phone. */
export const tooLarge = (kind: HandedFile['kind'], size: number): boolean => kind !== 'image' && size > TEXT_MAX;

export function sizeText(bytes: number): string {
  if (bytes < 1024) return `${bytes} bytes`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** The policy of a handed page: no script, no network. */
const HANDED_POLICY = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'; form-action 'none'";

const headFor = (policy: string): string =>
  `<meta http-equiv="Content-Security-Policy" content="${policy}">` +
  `<meta http-equiv="x-dns-prefetch-control" content="off">` +
  `<meta charset="utf-8">` +
  `<meta name="viewport" content="width=device-width, initial-scale=1">`;

export const SAFE_HTML_LINE = 'Shown without scripts or network';

/** Tags removed from a handed page. link, meta and base: the policy does not govern preconnect or
 * dns-prefetch links, and a refresh meta is a navigation. iframe, frame, frameset, object and embed: a
 * nested document (an iframe's `srcdoc`, whose entities the parser decodes into markup) has its own hints
 * that the inherited policy does not govern either. */
const OPENING = /<(link|meta|base|iframe|frame|frameset|object|embed)(?=[\s/>])/gi;

/** The page without the tags in OPENING, each removed up to its closing `>` (a quoted value may
 * hold `>`; any quote is taken as opening one, which can only make a removal longer than the parser's tag).
 * One pass, linear in the page: an unterminated tag stops the removal and is left for `withCsp` to turn into
 * text, as is any new opening that a removal joined together. */
function withoutTags(html: string): string {
  const re = new RegExp(OPENING.source, 'gi');
  const out: string[] = [];
  let kept = 0;
  let m: RegExpExecArray | null;
  while ((m = re.exec(html))) {
    let j = m.index + m[0].length;
    let quote: string | null = null;
    for (; j < html.length; j++) {
      const c = html[j];
      if (quote) {
        if (c === quote) quote = null;
      } else if (c === '"' || c === "'") quote = c;
      else if (c === '>') break;
    }
    if (j >= html.length) break;
    out.push(html.slice(kept, m.index));
    kept = j + 1;
    re.lastIndex = kept;
  }
  out.push(html.slice(kept));
  return out.join('');
}

/** A doctype at the very start of the page: after at most one byte-order mark and HTML whitespace only
 * (not JavaScript's wider `\s`, which takes characters the parser treats as text). */
const LEADING_DOCTYPE = /^\uFEFF?[\t\n\f\r ]*<!doctype[^>]*>/i;

/** The page behind our own doctype and head: policy, dns-prefetch off, charset, viewport. Nothing of the
 * page ever comes before them, so the parser always puts our policy in the head; only a doctype at the
 * very start is dropped (ours replaces it), anything else is kept where it is. Every opening in OPENING
 * (link, meta, base, and the frame, object and embed tags) is removed. Whatever opening is left (unterminated, or joined by a removal) becomes
 * text. Nothing then loads from the network. The handed policy runs no script; for a policy that allows
 * script, the caller's policy decides, and the web view's JavaScript switch is the real control. */
export function withPolicy(html: string, policy: string): string {
  const rest = html.replace(LEADING_DOCTYPE, '');
  return '<!doctype html>' + headFor(policy) + withoutTags(rest).replace(OPENING, '&lt;$1');
}

/** A handed page: the policy above. */
export const withCsp = (html: string): string => withPolicy(html, HANDED_POLICY);

/** One read of a command's state: `seq` numbers it as made, `made` is when. */
export type StateRead = { seq: number; made: number; state: HandoffState; exit: number | null };

/** The read made last of the one kept and the one that just answered: the state to show, whenever the
 * command itself arrives. */
export const newestRead = (kept: StateRead | null, next: StateRead): StateRead => (kept && kept.seq > next.seq ? kept : next);


/** A route parameter used in an API or socket path: only what the backend issues (workflow slugs are
 * lowercase letters, digits and hyphens; file and command ids are lowercase hex). Never `.`, `/`, `%`
 * or empty, so a link into the app cannot change which path is asked for. */
export function safeParam(value: unknown): string | null {
  return typeof value === 'string' && /^[a-z0-9][a-z0-9-]{0,63}$/.test(value) ? value : null;
}

/** A list the server answered, or, when it failed, what was shown before for the same workflow. */
export function keepFailed<T>(r: PromiseSettledResult<T[]>, before: T[], same: boolean): T[] {
  if (r.status === 'fulfilled' && Array.isArray(r.value)) return r.value;
  return same ? before : [];
}

/** The key row and the typing field belong to a command that waits or runs: once it has ended (or before
 * it is read) they are not shown at all, rather than greyed. */
export const keyRowShown = (state: HandoffState | null): boolean => state === 'waiting' || state === 'running';

export type ShellBody = 'locked' | 'lapsed' | 'gone' | 'denied' | 'loading' | 'terminal';

/** A read made this long after Run that still says `waiting` means the Enter was not taken. */
export const RUN_CHECK_MS = 1000;
export const STARTING = 'Starting…';
export const NOT_STARTED = 'It has not started: press Enter below';

/** What the shell screen shows, and whether Run and the keys are offered.
 * `state`: null until the command is read. `closedCode`: the terminal's final close code (4404 also when
 * the read says it is gone). `ran`: Run was pressed here. `ready`: the terminal has shown its scrollback
 * long enough for the backend to take an Enter. `sinceRun`: how long after Run the read that gave `state`
 * was made (null when none since). Nothing but Run's one Enter can reach a waiting command, until a read
 * at least RUN_CHECK_MS after Run still says waiting: then the key row's Enter is the fallback. */
export function shellView(a: {
  held: boolean;
  state: HandoffState | null;
  closedCode: number | null;
  ran: boolean;
  ready: boolean;
  sinceRun: number | null;
}): { body: ShellBody; run: boolean; runEnabled: boolean; keys: boolean; hint: string | null } {
  const only = (body: ShellBody) => ({ body, run: false, runEnabled: false, keys: false, hint: null });
  if (a.closedCode === 4404) return only('gone');
  if (a.closedCode === 4403) return only('denied');
  if (!a.held) return only(a.closedCode === 4423 ? 'lapsed' : 'locked');
  if (a.state === null) return only('loading');
  const terminal = { body: 'terminal' as const, run: false, runEnabled: false, keys: false, hint: null };
  if (a.state === 'running') return { ...terminal, keys: true };
  if (a.state !== 'waiting') return terminal;
  if (!a.ran) return { ...terminal, run: true, runEnabled: a.ready };
  const late = a.sinceRun !== null && a.sinceRun >= RUN_CHECK_MS;
  return late ? { ...terminal, keys: true, hint: NOT_STARTED } : { ...terminal, hint: STARTING };
}
