import { encodeChunks } from './chunks';

/** The part of a WebSocket the relay uses. */
export interface WebSocketLike {
  onmessage: ((e: { data: unknown }) => void) | null;
  onclose: ((e: { code?: number }) => void) | null;
  close(): void;
}

export interface TvToken {
  token: string;
  expires_in: number;
}

export interface RelayDeps {
  /** Sends one Cast message (a chunk) to the TV. */
  send: (json: string) => void;
  /** Opens the backend socket for a path such as `/ws/tv?tv=…&media=inline`. */
  open: (path: string) => WebSocketLike;
  issue: (slug: string) => Promise<TvToken>;
  revoke: (token: string) => Promise<void>;
  /** The backend refused the token (4401: expired or revoked). The relay has stopped; the caller may start it again. */
  onRefused?: () => void;
}

function isGone(raw: string): boolean {
  if (raw.length > 200) return false; // a `gone` message is tiny
  try {
    return (JSON.parse(raw) as { type?: unknown }).type === 'gone';
  } catch {
    return false;
  }
}

const BACKOFF_MS = [1000, 2000, 4000, 8000, 15000, 30000];

/** Hands the feed of one workflow to the TV: the phone holds the socket and forwards every message over
 * the Cast channel in chunks. The TV token is revoked whenever the cast ends or moves to another workflow. */
export class Relay {
  private token: string | null = null;
  private ws: WebSocketLike | null = null;
  private renewTimer: ReturnType<typeof setTimeout> | undefined;
  private retryTimer: ReturnType<typeof setTimeout> | undefined;
  private attempt = 0;
  private gone = false;
  private messages = 0;
  /** Chunk ids start with this, so pieces of an earlier relay's message never join this one's on the TV. */
  private readonly idPrefix = Math.random().toString(36).slice(2, 10) || 'r';
  /** Bumped by every start and stop, so work that was overtaken drops its result. */
  private run = 0;

  constructor(private deps: RelayDeps) {}

  async start(slug: string): Promise<void> {
    await this.stop();
    const run = ++this.run;
    const issued = await this.deps.issue(slug);
    if (run !== this.run) {
      await this.revokeQuietly(issued.token);
      return;
    }
    this.token = issued.token;
    this.gone = false;
    this.attempt = 0;
    this.scheduleRenew(issued.expires_in, slug);
    this.connect();
  }

  /** Closes and revokes the old feed before the new one is opened. */
  async switchTo(slug: string): Promise<void> {
    await this.start(slug);
  }

  async stop(): Promise<void> {
    this.run++;
    clearTimeout(this.renewTimer);
    clearTimeout(this.retryTimer);
    const ws = this.ws;
    const token = this.token;
    this.ws = null;
    this.token = null;
    if (ws) {
      ws.onmessage = null;
      ws.onclose = null;
      ws.close();
    }
    if (token) await this.revokeQuietly(token);
  }

  private connect() {
    const token = this.token;
    if (!token) return;
    const sock = this.deps.open(`/ws/tv?tv=${encodeURIComponent(token)}&media=inline`);
    this.ws = sock;
    sock.onmessage = (e) => {
      if (this.ws !== sock || typeof e.data !== 'string') return;
      if (isGone(e.data)) this.gone = true;
      if (this.attempt) this.attempt = 0;
      for (const piece of encodeChunks(e.data, `${this.idPrefix}-m${++this.messages}`)) this.deps.send(piece);
    };
    sock.onclose = (e) => {
      if (this.ws !== sock) return;
      this.ws = null;
      if (this.gone || !this.token || e?.code === 4404) return; // gone
      if (e?.code === 4401) {
        if (token !== this.token) return this.connect(); // revoked by our own renewal: the new token is in place
        return void this.deps.onRefused?.(); // the current token expired or was revoked
      }
      this.retryTimer = setTimeout(() => this.connect(), BACKOFF_MS[Math.min(this.attempt++, BACKOFF_MS.length - 1)]);
    };
  }

  /** A new token at half the lifetime; reconnects use it, and the old one is revoked once it is in place. */
  private scheduleRenew(expiresIn: number, slug: string) {
    const run = this.run;
    this.renewTimer = setTimeout(async () => {
      try {
        const next = await this.deps.issue(slug);
        if (run !== this.run) return void (await this.revokeQuietly(next.token));
        const old = this.token;
        this.token = next.token;
        if (old) await this.revokeQuietly(old);
        this.scheduleRenew(next.expires_in, slug);
      } catch {
        if (run === this.run) this.scheduleRenew(expiresIn / 2, slug); // try again sooner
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
