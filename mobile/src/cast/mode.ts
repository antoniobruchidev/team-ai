import type { TvToken } from './relay';

export type CastMode = { mode: 'direct'; base: string } | { mode: 'relay' };

/** Direct when the TV can reach TeamAI itself (a normalised `https://host[:port]` TV address), else relay.
 * `base` is host[:port] with no scheme, as the TV page wants it. */
export function chooseMode(tvAddress: string | null): CastMode {
  const m = tvAddress ? /^https:\/\/([^/]+)$/i.exec(tvAddress) : null;
  return m ? { mode: 'direct', base: m[1] } : { mode: 'relay' };
}

/** Reads a message from the TV page; `direct_failed` calls `switchToRelay`. Returns true when it did. */
export function onTvMessage(data: unknown, switchToRelay: () => void): boolean {
  try {
    const m = typeof data === 'string' ? JSON.parse(data) : data;
    if (m && typeof m === 'object' && (m as { type?: unknown }).type === 'direct_failed') {
      switchToRelay();
      return true;
    }
  } catch {
    // not for us
  }
  return false;
}

export interface DirectLinkDeps {
  send: (json: string) => void;
  issue: (slug: string) => Promise<TvToken>;
  revoke: (token: string) => Promise<void>;
}

/** The TV reads the feed itself; the phone only issues the token, tells the TV where to go and keeps the token fresh. */
export class DirectLink {
  private token: string | null = null;
  private base: string | null = null;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private run = 0;

  constructor(private deps: DirectLinkDeps) {}

  async start(slug: string, base: string): Promise<void> {
    await this.stop();
    const run = ++this.run;
    const issued = await this.deps.issue(slug);
    if (run !== this.run) return void (await this.revokeQuietly(issued.token));
    this.token = issued.token;
    this.base = base;
    this.deps.send(JSON.stringify({ type: 'direct', base, token: issued.token }));
    this.schedule(issued.expires_in, slug);
  }

  /** Revokes the old token before the new one is issued, then tells the TV afresh. */
  async switchTo(slug: string): Promise<void> {
    const base = this.base;
    if (!base) return;
    await this.start(slug, base);
  }

  async stop(): Promise<void> {
    this.run++;
    clearTimeout(this.timer);
    const token = this.token;
    this.token = null;
    this.base = null;
    if (token) await this.revokeQuietly(token);
  }

  private schedule(expiresIn: number, slug: string) {
    const run = this.run;
    this.timer = setTimeout(async () => {
      try {
        const next = await this.deps.issue(slug);
        if (run !== this.run) return void (await this.revokeQuietly(next.token));
        const old = this.token;
        this.token = next.token;
        this.deps.send(JSON.stringify({ type: 'token', token: next.token }));
        if (old) await this.revokeQuietly(old);
        this.schedule(next.expires_in, slug);
      } catch {
        if (run === this.run) this.schedule(expiresIn / 2, slug);
      }
    }, (expiresIn * 1000) / 2);
  }

  private async revokeQuietly(token: string) {
    try {
      await this.deps.revoke(token);
    } catch {
      // it expires by itself
    }
  }
}
