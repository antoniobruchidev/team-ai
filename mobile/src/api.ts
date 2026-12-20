import Constants from 'expo-constants';
import { Platform } from 'react-native';
import { noteAnswer, setUnreachable } from './reach';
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

/** The headers `api()` sends, for players and images that fetch a file themselves. Needs the session loaded. */
export function authHeaders(): Record<string, string> {
  const session = cachedSession();
  if (!session) throw new ApiError(401, null, 'Not signed in');
  return requestHeaders(session);
}

/** How long a request may take, the body included, before it is given up: most calls. */
export const TIMEOUT_MS = 15_000;
/** The shell unlock, starting the super-operator and every `apiRaw` call. */
export const SLOW_TIMEOUT_MS = 30_000;
/** A voice clip: the machine transcribes it before it answers. */
export const TRANSCRIBE_TIMEOUT_MS = 270_000;

/** The one refusal a timed-out request gives. It may have reached the server: callers never send it again. */
export const timeoutError = (): ApiError => new ApiError(408, 'timeout', 'TeamAI did not answer in time');

export const isTimeout = (e: unknown): boolean => e instanceof ApiError && e.status === 408 && e.code === 'timeout';

/** Runs `work` with a signal that aborts after `ms`, and gives up then with `timeoutError()` whether or not
 * the work notices the abort. `keepArmed`: the abort still fires after `work` returned (a body the caller
 * reads later is cut off at the same deadline); the 408 itself is only for a deadline hit inside `work`. */
export async function withDeadline<T>(ms: number, work: (signal: AbortSignal) => Promise<T>, keepArmed = false): Promise<T> {
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const deadline = new Promise<never>((_resolve, reject) => {
    timer = setTimeout(() => {
      controller.abort();
      reject(timeoutError());
    }, ms);
  });
  try {
    return await Promise.race([work(controller.signal), deadline]);
  } catch (e) {
    throw controller.signal.aborted ? timeoutError() : e;
  } finally {
    if (!keepArmed) clearTimeout(timer);
  }
}

/** A timeout means TeamAI cannot be reached as much as a network failure does. */
async function noting<T>(request: Promise<T>): Promise<T> {
  try {
    return await request;
  } catch (e) {
    if (isTimeout(e)) setUnreachable(true);
    throw e;
  }
}

/** fetch, noting whether TeamAI answered at all: any HTTP answer means it is reachable. */
async function reached(url: string, init: RequestInit): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(url, init);
  } catch (e) {
    setUnreachable(true);
    throw e;
  }
  setUnreachable(false);
  if (res.ok) noteAnswer();
  return res;
}

export async function api<T>(
  path: string,
  init: { method?: string; json?: unknown; body?: FormData; unlock?: boolean; timeoutMs?: number } = {},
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
  // One request, never sent again: on a timeout it may have reached the server already.
  return noting(withDeadline(init.timeoutMs ?? TIMEOUT_MS, async (signal) => {
    // 'omit' keeps React Native's native cookie jar (iOS NSHTTPCookieStorage, Android CookieHandler)
    // out of the request, so the explicit Cookie header above is the only one sent.
    const res = await reached(`${session.base}${path}`, {
      method: init.method ?? 'GET',
      headers,
      body,
      credentials: 'omit',
      signal,
    });
    if (!res.ok) throw await errorFrom(res);
    if (res.status === 204) return undefined as T;
    const text = await res.text();
    try {
      return JSON.parse(text) as T;
    } catch {
      throw new ApiError(502, null, 'Unexpected answer');
    }
  }));
}

/** The token goes in the query because that is the backend's WebSocket contract. The headers are for
 * `new WebSocket(url, undefined, { headers })`. Needs the session already loaded (the root layout does that).
 * `ownerToken: false` leaves the phone's own token out, for a socket whose path carries another (a TV token). */
export function socketUrl(
  path: string,
  opts: { unlock?: boolean; ownerToken?: boolean } = {},
): { url: string; headers: Record<string, string> } {
  const session = cachedSession();
  if (!session) throw new ApiError(401, null, 'Not signed in');
  const base = session.base.replace(/^http/i, 'ws');
  const query = opts.ownerToken === false ? [] : [`token=${encodeURIComponent(session.token)}`];
  const unlock = getUnlock();
  if (opts.unlock && unlock) query.push(`unlock=${encodeURIComponent(unlock)}`);
  const rest = query.length ? `${path.includes('?') ? '&' : '?'}${query.join('&')}` : '';
  return {
    url: `${base}${path}${rest}`,
    headers: { 'User-Agent': userAgent(), ...deviceCookie(session.device) },
  };
}

/** A GET whose body is not JSON (a handed file's text or bytes): the same headers and refusals as `api`,
 * and the response itself, so the caller reads `text()` or `arrayBuffer()` and the Content-Type. With
 * `maxBytes`, a body the server says is larger is refused (413, code `too_large`) before it is read.
 * The 30 s deadline covers the caller's body read too: past it the read is aborted. */
export async function apiRaw(path: string, init: { unlock?: boolean; maxBytes?: number } = {}): Promise<Response> {
  const session = await loadSession();
  if (!session) throw new ApiError(401, null, 'Not signed in');
  const headers = requestHeaders(session, init.unlock);
  return noting(withDeadline(
    SLOW_TIMEOUT_MS,
    async (signal) => {
      const res = await reached(`${session.base}${path}`, { method: 'GET', headers, credentials: 'omit', signal });
      if (!res.ok) throw await errorFrom(res);
      if (init.maxBytes !== undefined) {
        const length = Number(res.headers.get('Content-Length'));
        if (Number.isFinite(length) && length > init.maxBytes) throw new ApiError(413, 'too_large', 'too_large');
      }
      return res;
    },
    true,
  ));
}
