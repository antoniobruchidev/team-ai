import { AppState } from 'react-native';
import { socketUrl } from './api';

/** One terminal socket of the backend: `/ws/operator/{slug}/terminal`, the super-operator's or a handed shell's. */
export type FeedTarget = {
  path: string;
  /** Sends the held shell unlock with the socket. */
  unlock?: boolean;
  /** Lets `send` write to the socket; without it nothing is ever sent. */
  input?: boolean;
};

export type FeedHandlers = {
  /** The server's terminal size: the first text frame, when the session has one. */
  onSize(cols: number, rows: number): void;
  /** Raw PTY output; the first chunk after a (re)connect is the scrollback. */
  onData(bytes: Uint8Array): void;
  /** A new socket is about to replay the scrollback: clear what was drawn. */
  onReset(): void;
  /** The server refused the socket for good (4403, 4404, 4409, 4423): no more reconnects. */
  onClosed(code: number): void;
};

export type Feed = { close(): void; send(bytes: Uint8Array): void };

/** Close codes after which reconnecting cannot help. */
export const FINAL_CODES = [4403, 4404, 4409, 4423];
/** Waits before each retry after an unclean close; the last one repeats. */
export const RETRY_DELAYS_MS = [1000, 2000, 5000, 10000];

type SocketCtor = new (
  url: string,
  protocols: string | string[] | undefined,
  options: { headers: Record<string, string> },
) => WebSocket;

const awake = () => AppState.currentState !== 'background' && AppState.currentState !== 'inactive';

/** Opens the terminal socket and keeps it open: reconnects with backoff after a drop, closes while the
 * app is in the background and reopens on return. Every socket after the first starts with `onReset`. */
export function connect(target: FeedTarget, handlers: FeedHandlers): Feed {
  let ws: WebSocket | null = null;
  let retry: ReturnType<typeof setTimeout> | null = null;
  let attempt = 0;
  let opened = 0; // sockets that reached open
  let done = false; // close() called, or a final code

  const cancelRetry = () => {
    if (retry !== null) clearTimeout(retry);
    retry = null;
  };

  const drop = () => {
    const s = ws;
    ws = null;
    if (!s) return;
    s.onopen = s.onmessage = s.onclose = s.onerror = null;
    s.close();
  };

  const open = () => {
    retry = null;
    if (done || ws) return;
    const { url, headers } = socketUrl(target.path, { unlock: target.unlock });
    const s = new (WebSocket as unknown as SocketCtor)(url, undefined, { headers });
    s.binaryType = 'arraybuffer';
    ws = s;
    let heard = false;
    s.onopen = () => {
      if (opened++ > 0) handlers.onReset();
    };
    s.onmessage = (e: MessageEvent) => {
      if (!heard) {
        heard = true;
        attempt = 0; // a socket that talks resets the backoff
      }
      if (typeof e.data === 'string') {
        let size: unknown;
        try {
          size = (JSON.parse(e.data) as { size?: unknown }).size;
        } catch {
          return;
        }
        if (Array.isArray(size) && size.length === 2) handlers.onSize(Number(size[0]), Number(size[1]));
      } else if (e.data instanceof ArrayBuffer) {
        handlers.onData(new Uint8Array(e.data));
      }
    };
    s.onclose = (e: CloseEvent) => {
      ws = null;
      if (done) return;
      if (FINAL_CODES.includes(e.code)) {
        done = true;
        sub.remove();
        handlers.onClosed(e.code);
        return;
      }
      const wait = RETRY_DELAYS_MS[Math.min(attempt, RETRY_DELAYS_MS.length - 1)];
      attempt++;
      retry = setTimeout(open, wait);
    };
  };

  const sub = AppState.addEventListener('change', (state) => {
    if (done) return;
    if (state === 'active') {
      if (!ws && retry === null) {
        attempt = 0;
        open();
      }
    } else {
      cancelRetry();
      drop();
    }
  });
  if (awake()) open();

  return {
    close() {
      if (done) return;
      done = true;
      cancelRetry();
      drop();
      sub.remove();
    },
    send(bytes: Uint8Array) {
      if (target.input && ws && ws.readyState === 1) ws.send(bytes);
    },
  };
}
