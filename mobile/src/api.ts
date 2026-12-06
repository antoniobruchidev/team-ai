import Constants from 'expo-constants';
import { Platform } from 'react-native';
import { loadSession, cachedSession } from './session';
import { getUnlock } from './unlockToken';

export class ApiError extends Error {
  status: number;
  code: string | null;
  constructor(status: number, code: string | null, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
  }
}

/** A label only: anything can send this header, so nothing may depend on it. */
export function userAgent(): string {
  const version = Constants.expoConfig?.version ?? '0';
  return `TeamAI-App/${version} (${Platform.OS === 'ios' ? 'iOS' : 'Android'})`;
}

function deviceCookie(device: string | null): Record<string, string> {
  return device ? { Cookie: `harness_device=${device}` } : {};
}

async function errorFrom(res: Response): Promise<ApiError> {
  let code: string | null = null;
  let message = `Request failed (${res.status})`;
  try {
    const body = JSON.parse(await res.text());
    const detail = body?.detail;
    if (typeof detail === 'string') message = detail;
    else if (Array.isArray(detail?.problems) && detail.problems.every((x: unknown) => typeof x === 'string')) {
      message = detail.problems.join('; ') || message;
    } else if (detail && typeof detail.error === 'string') {
      code = detail.error;
      message = detail.error;
    }
  } catch {
    // not JSON: keep the generic message
  }
  return new ApiError(res.status, code, message);
}

/** The headers every request carries, plus the unlock when asked for and held. */
function requestHeaders(session: { token: string; device: string | null }, unlock?: boolean): Record<string, string> {
  const headers: Record<string, string> = {
    'User-Agent': userAgent(),
    Authorization: `Bearer ${session.token}`,
    ...deviceCookie(session.device),
  };
  const held = getUnlock();
  if (unlock && held) headers['X-Shell-Unlock'] = held;
  return headers;
}

export async function api<T>(
  path: string,
  init: { method?: string; json?: unknown; body?: FormData; unlock?: boolean } = {},
): Promise<T> {
  const session = await loadSession();
  if (!session) throw new ApiError(401, null, 'Not signed in');
  const headers = requestHeaders(session, init.unlock);
  let body: string | FormData | undefined;
  if (init.json !== undefined) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(init.json);
  } else if (init.body) {
    body = init.body;
  }
  // 'omit' keeps React Native's native cookie jar (iOS NSHTTPCookieStorage, Android CookieHandler)
  // out of the request, so the explicit Cookie header above is the only one sent.
  const res = await fetch(`${session.base}${path}`, {
    method: init.method ?? 'GET',
    headers,
    body,
    credentials: 'omit',
  });
  if (!res.ok) throw await errorFrom(res);
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

/** The token goes in the query because that is the backend's WebSocket contract. The headers are for
 * `new WebSocket(url, undefined, { headers })`. Needs the session already loaded (the root layout does that). */
export function socketUrl(
  path: string,
  opts: { unlock?: boolean } = {},
): { url: string; headers: Record<string, string> } {
  const session = cachedSession();
  if (!session) throw new ApiError(401, null, 'Not signed in');
  const base = session.base.replace(/^http/i, 'ws');
  const query = [`token=${encodeURIComponent(session.token)}`];
  const unlock = getUnlock();
  if (opts.unlock && unlock) query.push(`unlock=${encodeURIComponent(unlock)}`);
  return {
    url: `${base}${path}${path.includes('?') ? '&' : '?'}${query.join('&')}`,
    headers: { 'User-Agent': userAgent(), ...deviceCookie(session.device) },
  };
}

/** A GET whose body is not JSON (a handed file's text or bytes): the same headers and refusals as `api`,
 * and the response itself, so the caller reads `text()` or `arrayBuffer()` and the Content-Type. With
 * `maxBytes`, a body the server says is larger is refused (413, code `too_large`) before it is read. */
export async function apiRaw(path: string, init: { unlock?: boolean; maxBytes?: number } = {}): Promise<Response> {
  const session = await loadSession();
  if (!session) throw new ApiError(401, null, 'Not signed in');
  const headers = requestHeaders(session, init.unlock);
  const res = await fetch(`${session.base}${path}`, { method: 'GET', headers, credentials: 'omit' });
  if (!res.ok) throw await errorFrom(res);
  if (init.maxBytes !== undefined) {
    const length = Number(res.headers.get('Content-Length'));
    if (Number.isFinite(length) && length > init.maxBytes) throw new ApiError(413, 'too_large', 'too_large');
  }
  return res;
}
