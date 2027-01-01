/**
 * This browser's half of the sign-in. The other half is a cookie, which the browser sends to every port of this host;
 * localStorage belongs to one host and port. TeamAI needs both (backend/app/browser_sessions.py). The sign-in link's page
 * stores it under this name (backend/app/api/login.py).
 */
const STORED = 'teamai.sign-in'

function signIn(): { key: string; media: string } | null {
  try {
    const s = JSON.parse(localStorage.getItem(STORED) ?? 'null') as { key?: unknown; media?: unknown } | null
    return s && typeof s.key === 'string' && typeof s.media === 'string' ? { key: s.key, media: s.media } : null
  } catch {
    return null // no storage, or not ours
  }
}

/** `fetch` of TeamAI's own API, signed in. Only for paths of this origin: the key must go nowhere else. */
export function signedFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const key = path.startsWith('/') && !path.startsWith('//') ? signIn()?.key : undefined
  return fetch(path, key ? { ...init, headers: { ...(init.headers as Record<string, string>), 'X-TeamAI-Key': key } } : init)
}

/** A socket of TeamAI's own, signed in: a browser can give a socket no header, only subprotocols. */
export function signedSocket(url: string): WebSocket {
  const key = signIn()?.key
  return key ? new WebSocket(url, ['teamai', `teamai-key.${key}`]) : new WebSocket(url)
}

/** The address of a stored file for `<img>`, `<video>` and links, which send no header. It opens files only, and only
 * with this browser's cookie. */
export function signedUrl(path: string): string {
  const media = signIn()?.media
  return media ? `${path}?media=${encodeURIComponent(media)}` : path
}
