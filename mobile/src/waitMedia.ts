export type Media = { kind: 'image' | 'audio' | 'video'; url: string };

const KINDS: Record<string, Media['kind']> = {
  png: 'image', jpg: 'image', jpeg: 'image', webp: 'image',
  wav: 'audio', mp3: 'audio', ogg: 'audio', m4a: 'audio',
  mp4: 'video', webm: 'video',
};

export function isBlobRef(v: unknown): v is { $blob: string } {
  return typeof v === 'object' && v !== null && typeof (v as { $blob?: unknown }).$blob === 'string';
}

const enc = encodeURIComponent;

/** One `{storage, path}` is upstream data: only a plain image, audio or video file inside a storage folder gets a URL. */
function mediaOf(base: string, slug: string, item: unknown): Media | null {
  if (typeof item !== 'object' || item === null) return null;
  const { storage, path } = item as { storage?: unknown; path?: unknown };
  if (typeof storage !== 'string' || !/^[A-Za-z0-9_-]+$/.test(storage)) return null;
  if (typeof path !== 'string') return null;
  const kind = KINDS[/\.([A-Za-z0-9]+)$/.exec(path)?.[1].toLowerCase() ?? ''];
  if (!kind) return null;
  if (path.startsWith('/') || /[\\\0]/.test(path) || /^[a-z][a-z0-9+.-]*:/i.test(path)) return null;
  const segments = path.split('/');
  if (segments.some((s) => s === '' || s === '..' || s === '.')) return null;
  return { kind, url: `${base}/api/workflows/${enc(slug)}/storage/${enc(storage)}/files/${segments.map(enc).join('/')}` };
}

/** The `clip` input: one `{storage, path}` or a list of them; entries that are not safe media are dropped. */
export function mediaList(base: string, slug: string, clip: unknown): Media[] {
  const items = Array.isArray(clip) ? clip : [clip];
  return items.map((i) => mediaOf(base, slug, i)).filter((m): m is Media => m !== null);
}

/** The policy of a Display page: its own script and style run; nothing loads from or goes to the network. */
export const PAGE_CSP =
  "default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; media-src data:; form-action 'none'; base-uri 'none'";
