import { ApiError, userAgent } from './api';
import { saveSession, type Session } from './session';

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

/** What is wrong with a pasted or scanned link, or null when it can be used. iPhone refuses plain http. */
export function linkProblem(link: string, os: string): string | null {
  const parsed = parseConnectLink(link);
  if (!parsed) return 'This is not a TeamAI connect link';
  if (os === 'ios' && parsed.base.startsWith('http://')) return 'The address must start with https';
  return null;
}

/** Redeems the one-use code. An allowed or pending device is saved so the app can use it or poll. */
export async function pair(link: ConnectLink): Promise<Session | 'pending' | 'denied'> {
  const res = await fetch(`${link.base}/api/login/pair`, {
    method: 'POST',
    headers: {
      'User-Agent': userAgent(),
      Authorization: `Bearer ${link.token}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ pair: link.pair }),
    credentials: 'omit',
  });
  if (!res.ok) throw new ApiError(res.status, null, res.status === 403 ? 'The link was refused' : `Request failed (${res.status})`);
  const answer = (await res.json()) as { device: string | null; state: 'allowed' | 'pending' | 'denied' };
  if (answer.state === 'denied') return 'denied';
  const session: Session = { base: link.base, token: link.token, device: answer.device };
  await saveSession(session);
  return answer.state === 'pending' ? 'pending' : session;
}
