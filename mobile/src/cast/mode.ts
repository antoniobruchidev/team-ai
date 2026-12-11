import type { TvToken } from './relay';

export type CastMode = { mode: 'direct'; base: string } | { mode: 'relay' };

/** Direct when the TV can reach TeamAI itself (a normalised `https://host[:port]` TV address), else relay.
 * `base` is host[:port] with no scheme, as the TV page wants it. */
export function chooseMode(tvAddress: string | null): CastMode {
  const m = tvAddress ? /^https:\/\/([^/]+)$/i.exec(tvAddress) : null;
  return m ? { mode: 'direct', base: m[1] } : { mode: 'relay' };
}

/** Control messages carry the feed protocol's version; their readers take them with or without it. */
export const CONTROL_V = 1;

export interface TvMessageHandlers {
  /** The TV could not reach TeamAI itself: move to the relay. */
  directFailed: () => void;
  /** TeamAI refused the TV's token (expired or revoked): issue a fresh one. */
  directRefused: () => void;
}

/** Reads a message from the TV page and calls its handler. Returns true when it was one. */
export function onTvMessage(data: unknown, on: TvMessageHandlers): boolean {
  let type: unknown;
  try {
    const m = typeof data === 'string' ? JSON.parse(data) : data;
    type = m && typeof m === 'object' ? (m as { type?: unknown }).type : undefined;
  } catch {
    return false; // not for us
  }
  if (type === 'direct_failed') on.directFailed();
  else if (type === 'direct_refused') on.directRefused();
  else return false;
  return true;
}

export interface DirectLinkDeps {
  send: (json: string) => void;
  issue: (slug: string) => Promise<TvToken>;
  revoke: (token: string) => Promise<void>;
  /** A renewed token went to the TV. */
  onRenewed?: () => void;
}

/** How long an old token stays valid after its replacement went to the TV, so the TV moves to the new one
 * before the old one's revoke closes its feed. Stop casting revokes at once. */
export const REVOKE_DELAY_MS = 5000;

/** The TV reads the feed itself; the phone only issues the token, tells the TV where to go and keeps the token fresh.
 * A new token always reaches the TV before the old one is revoked (REVOKE_DELAY_MS later). */
export class DirectLink {
  private token: string | null = null;
  private base: string | null = null;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private run = 0;
  /** Old tokens waiting for their delayed revoke. */
  private retiring = new Map<string, ReturnType<typeof setTimeout>>();

  constructor(private deps: DirectLinkDeps) {}

  /** Issues a token for `slug`, sends the TV a `direct` message with it, then retires the previous token. */
  async start(slug: string, base: string): Promise<void> {
    const run = ++this.run;
    clearTimeout(this.timer);
    const issued = await this.deps.issue(slug);
    if (run !== this.run) return void (await this.revokeQuietly(issued.token));
    const old = this.token;
    this.token = issued.token;
    this.base = base;
    this.deps.send(JSON.stringify({ type: 'direct', v: CONTROL_V, base, token: issued.token }));
    this.schedule(issued.expires_in, slug);
    if (old) this.retire(old);
  }

  /** Issues the new workflow's token and tells the TV afresh; the old token is revoked REVOKE_DELAY_MS later. */
  async switchTo(slug: string): Promise<void> {
    const base = this.base;
    if (!base) return;
    await this.start(slug, base);
  }

  /** Stop casting: every token this link still holds is revoked at once. */
  async stop(): Promise<void> {
    this.run++;
    clearTimeout(this.timer);
    const tokens = [...this.retiring.keys()];
    for (const timer of this.retiring.values()) clearTimeout(timer);
    this.retiring.clear();
    if (this.token) tokens.push(this.token);
    this.token = null;
    this.base = null;
    await Promise.all(tokens.map((t) => this.revokeQuietly(t)));
  }

  private schedule(expiresIn: number, slug: string) {
    const run = this.run;
    this.timer = setTimeout(async () => {
      try {
        const next = await this.deps.issue(slug);
        if (run !== this.run) return void (await this.revokeQuietly(next.token));
        const old = this.token;
        this.token = next.token;
        this.deps.send(JSON.stringify({ type: 'token', v: CONTROL_V, token: next.token }));
        this.deps.onRenewed?.();
        if (old) this.retire(old);
        this.schedule(next.expires_in, slug);
      } catch {
        if (run === this.run) this.schedule(expiresIn / 2, slug);
      }
    }, (expiresIn * 1000) / 2);
  }

  private retire(token: string) {
    this.retiring.set(
      token,
      setTimeout(() => {
        this.retiring.delete(token);
        void this.revokeQuietly(token);
      }, REVOKE_DELAY_MS),
    );
  }

  private async revokeQuietly(token: string) {
    try {
      await this.deps.revoke(token);
    } catch {
      // it expires by itself
    }
  }
}
