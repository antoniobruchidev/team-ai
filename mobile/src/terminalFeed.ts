import { AppState } from 'react-native';
import { ApiError, socketUrl } from './api';
import { reportFailure } from './authSignal';
import { validSize } from './terminalSize';

/** One terminal socket of the backend: `/ws/operator/{slug}/terminal`, the super-operator's or a handed shell's. */
export type FeedTarget = {
  path: string;
  /** Sends the held shell unlock with the socket. */
  unlock?: boolean;
  /** Lets `send` write to the socket; without it nothing is ever sent. A function is read at each send. */
  input?: boolean | (() => boolean);
};

export type FeedHandlers = {
  /** The server's terminal size: the first text frame, when the session has one. */
  onSize(cols: number, rows: number): void;
  /** Raw PTY output; the first chunk after a (re)connect is the scrollback. */
  onData(bytes: Uint8Array): void;
  /** A new socket is about to replay the scrollback: clear what was drawn. */
  onReset(): void;
  /** The feed ended for good (4401, 4403, 4404, 4409, 4423): no more reconnects. 4401 also stands for
   * "no session" (the socket could not even be made). */
  onClosed(code: number): void;
  /** The socket opened (true), or an open one is gone (false): nothing new is drawn while it is down. */
  onUp?(up: boolean): void;
};

export type Feed = { close(): void; send(bytes: Uint8Array): void };

/** Close codes after which reconnecting cannot help. */
export const FINAL_CODES = [4401, 4403, 4404, 4409, 4423];
/** Signed out, or the device pending or denied: the app must go back through the gate. */
const GATE_ERRORS: Record<number, ApiError> = {
  4401: new ApiError(401, null, 'Not signed in'),
  4409: new ApiError(403, 'device_pending', 'device_pending'),
};
/** Waits before each retry after an unclean close; the last one repeats. */
export const RETRY_DELAYS_MS = [1000, 2000, 5000, 10000];

type SocketCtor = new (
  url: string,
  protocols: string | string[] | undefined,
  options: { headers: Record<string, string> },
) => WebSocket;

const awake = () => AppState.currentState !== 'background' && AppState.currentState !== 'inactive';

type SocketHooks = {
  /** A socket reached open; `again` when an earlier one had too. */
  onOpen?(again: boolean): void;
  /** A socket that had opened is gone, whoever closed it. */
  onDown?(): void;
  onMessage(data: unknown): void;
  /** Asked at each close that is not final: true ends it with code 0 instead of trying again. */
  givesUp?(): boolean;
  /** Closed for good: a final code, or 0. */
  onClosed(code: number): void;
};

/** Opens a socket of the backend and keeps it open: reconnects with backoff after a drop, closes while
 * the app is in the background and reopens on return. `send` writes only while the socket is open. */
export function keepOpen(
  target: { path: string; unlock?: boolean },
  hooks: SocketHooks,
): { close(): void; send(data: string | Uint8Array): void } {
  let ws: WebSocket | null = null;
  let retry: ReturnType<typeof setTimeout> | null = null;
  let attempt = 0;
  let opened = 0; // sockets that reached open
  let up = false; // the current one did
  let done = false; // close() called, or a final code

  const cancelRetry = () => {
    if (retry !== null) clearTimeout(retry);
    retry = null;
  };

  const down = () => {
    if (!up) return;
    up = false;
    hooks.onDown?.();
  };

  const drop = () => {
    const s = ws;
    ws = null;
    down();
    if (!s) return;
    s.onopen = s.onmessage = s.onclose = s.onerror = null;
    s.close();
  };

  /** Ends it for good; `cause` is what sends the app back through the gate, if anything. */
  const end = (code: number, cause: unknown) => {
    done = true;
    cancelRetry();
    drop();
    sub.remove();
    hooks.onClosed(code);
    if (cause !== undefined) reportFailure(cause);
  };

  const open = () => {
    retry = null;
    if (done || ws) return;
    let s: WebSocket;
    try {
      const { url, headers } = socketUrl(target.path, { unlock: target.unlock });
      s = new (WebSocket as unknown as SocketCtor)(url, undefined, { headers });
    } catch (e) {
      // No session (signed out meanwhile) or an unusable address: retrying cannot help.
      end(4401, e);
      return;
    }
    s.binaryType = 'arraybuffer';
    ws = s;
    let heard = false;
    s.onopen = () => {
      up = true;
      hooks.onOpen?.(opened++ > 0);
    };
    s.onmessage = (e: MessageEvent) => {
      if (!heard) {
        heard = true;
        attempt = 0; // a socket that talks resets the backoff
      }
      hooks.onMessage(e.data);
    };
    s.onclose = (e: CloseEvent) => {
      ws = null;
      down();
      if (done) return;
      if (FINAL_CODES.includes(e.code)) {
        end(e.code, GATE_ERRORS[e.code]);
        return;
      }
      if (hooks.givesUp?.()) {
        end(0, undefined);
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
    send(data) {
      if (ws && ws.readyState === 1) ws.send(data);
    },
  };
}

/** Opens the terminal socket and keeps it open. Every socket after the first starts with `onReset`. */
export function connect(target: FeedTarget, handlers: FeedHandlers): Feed {
  const socket = keepOpen(target, {
    onOpen(again) {
      if (again) handlers.onReset();
      handlers.onUp?.(true);
    },
    onDown: () => handlers.onUp?.(false),
    onMessage(data) {
      if (typeof data === 'string') {
        let size: unknown;
        try {
          size = (JSON.parse(data) as { size?: unknown }).size;
        } catch {
          return;
        }
        if (Array.isArray(size) && size.length === 2 && validSize(size[0], size[1])) handlers.onSize(size[0], size[1]);
      } else if (data instanceof ArrayBuffer) {
        handlers.onData(new Uint8Array(data));
      }
    },
    onClosed: (code) => handlers.onClosed(code),
  });
  return {
    close: socket.close,
    send(bytes: Uint8Array) {
      const input = typeof target.input === 'function' ? target.input() : target.input;
      if (input) socket.send(bytes);
    },
  };
}
