import { ApiError, SLOW_TIMEOUT_MS, userAgent, withDeadline } from './api';
import { saveSession, type Session } from './session';
import { hostOf } from './settings';

export type ConnectLink = { base: string; token: string; pair: string };

const LINK = /^(https?):\/\/([A-Za-z0-9.\-]+|\[[0-9A-Fa-f:.]+\])(:\d{1,5})?\/login\/?\?([^#]*)(#.*)?$/i;

export function parseConnectLink(text: string): ConnectLink | null {
  const m = LINK.exec(text.trim());
  if (!m) return null;
  const params: Record<string, string> = {};
  for (const part of m[4].split('&')) {
    const eq = part.indexOf('=');
    if (eq < 0) continue;
    try {
      params[decodeURIComponent(part.slice(0, eq))] = decodeURIComponent(part.slice(eq + 1).replace(/\+/g, ' '));
    } catch {
      return null;
    }
  }
  if (!params.token) return null;
  return { base: `${m[1].toLowerCase()}://${m[2]}${m[3] ?? ''}`, token: params.token, pair: params.pair ?? '' };
}

/** What is wrong with a pasted or scanned link, or null when it can be used. Plain http is refused on both platforms. */
export function linkProblem(link: string): string | null {
  const parsed = parseConnectLink(link);
  if (!parsed) return 'This is not a TeamAI connect link';
  if (parsed.base.startsWith('http://')) return 'The address must start with https';
  return null;
}

/** What the sign-in screen shows after pair() returned (not threw): a problem, or null to carry on. */
export function pairOutcome(result: Session | 'pending' | 'denied'): { problem: string } | null {
  return result === 'denied' ? { problem: 'The owner denied this device' } : null;
}

/** Why pairing failed, in words the owner can act on. A TeamAI from before the app has no pairing route
 * and answers 404 or 405: that is the server's age, not the link's fault. */
export function pairProblem(e: unknown): string {
  const status = e instanceof ApiError ? e.status : null;
  if (status === 404 || status === 405) return 'This TeamAI is too old for the app. Update it, restart it and show a new Connect phone code.';
  if (status === 408) return 'TeamAI did not answer in time. Show a new Connect phone code and try again.';
  if (status === null) return 'Cannot reach TeamAI at this address. Check the connection and that the phone trusts its certificate.';
  return 'Could not sign in with this link. Show a new Connect phone code and try again.';
}

/** Asked before pairing, for a scan and a pasted link alike: which server the phone is about to trust.
 * Host and port only: never the token or the code. */
export function connectQuestion(link: ConnectLink): string {
  return `Connect to ${hostOf(link.base)}?`;
}

/** A failed code is scanned again at once if the camera stays on: ignore the same data until the user asks again. */
export function isRepeatScan(last: string | null, data: string): boolean {
  return last !== null && last === data;
}

/** Redeems the one-use code. An allowed or pending device is saved so the app can use it or poll. */
export async function pair(link: ConnectLink): Promise<Session | 'pending' | 'denied'> {
  // The code is used up by the first request that arrives: on a timeout it is never sent again.
  const answer = await withDeadline(SLOW_TIMEOUT_MS, async (signal) => {
    const res = await fetch(`${link.base}/api/login/pair`, {
      method: 'POST',
      headers: {
        'User-Agent': userAgent(),
        Authorization: `Bearer ${link.token}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ pair: link.pair }),
      credentials: 'omit',
      signal,
    });
    if (!res.ok) throw new ApiError(res.status, null, res.status === 403 ? 'The link was refused' : `Request failed (${res.status})`);
    return { status: res.status, body: (await res.json()) as { device: string | null; state: 'allowed' | 'pending' | 'denied' } };
  });
  if (answer.body.state === 'denied') return 'denied';
  if (answer.body.state !== 'allowed' && answer.body.state !== 'pending') throw new ApiError(answer.status, null, 'Unexpected answer from the server');
  const session: Session = { base: link.base, token: link.token, device: answer.body.device };
  await saveSession(session);
  return answer.body.state === 'pending' ? 'pending' : session;
}
