// Messages between the app and the terminal page, and the outbox that delivers them.
// Pure: no React Native imports.
import { toBase64 } from './base64';

/** App -> page, delivered by `window.__teamaiTerminal(msg)` through injectJavaScript. Each `reset` has a
 * new `turn`, and the screens after it say it back: a late screen of before can be told apart. */
export type ToPage =
  | { type: 'size'; cols: number; rows: number }
  | { type: 'data'; data: string } // base64
  | { type: 'reset'; turn: number };

/** Page -> app, through window.ReactNativeWebView.postMessage. `wrapped`: see liveScreen in
 * terminalRows.ts; missing means none. */
export type FromPage = { type: 'ready' } | { type: 'screen'; turn: number; lines: string[]; wrapped?: number[] };

export type FrameScheduler = { request(cb: () => void): number; cancel(id: number): void };

export type Outbox = { push(item: ToPage | Uint8Array): void; dispose(): void };

/** Collects what goes to the page and delivers it as one injected script per frame; output bytes
 * queued in a row become one base64 `data` message. */
export function createOutbox(inject: (script: string) => void, frames: FrameScheduler): Outbox {
  let items: (ToPage | Uint8Array)[] = [];
  let frame: number | null = null;

  const flush = () => {
    frame = null;
    const msgs: ToPage[] = [];
    let run: Uint8Array[] = [];
    const endRun = () => {
      if (!run.length) return;
      const all = new Uint8Array(run.reduce((n, b) => n + b.length, 0));
      let at = 0;
      for (const b of run) {
        all.set(b, at);
        at += b.length;
      }
      msgs.push({ type: 'data', data: toBase64(all) });
      run = [];
    };
    for (const item of items) {
      if (item instanceof Uint8Array) run.push(item);
      else {
        endRun();
        msgs.push(item);
      }
    }
    endRun();
    items = [];
    if (!msgs.length) return;
    const calls = msgs.map((m) => `window.__teamaiTerminal(${JSON.stringify(m)})`).join(',');
    inject(`window.__teamaiTerminal&&(${calls});true;`);
  };

  return {
    push(item) {
      items.push(item);
      if (frame === null) frame = frames.request(flush);
    },
    dispose() {
      if (frame !== null) frames.cancel(frame);
      frame = null;
      items = [];
    },
  };
}

/** The page's message, or null for anything that is not one. */
export function parsePageMessage(data: string): FromPage | null {
  let msg: unknown;
  try {
    msg = JSON.parse(data);
  } catch {
    return null;
  }
  if (!msg || typeof msg !== 'object') return null;
  const m = msg as { type?: unknown; turn?: unknown; lines?: unknown; wrapped?: unknown };
  if (m.type === 'ready') return { type: 'ready' };
  if (m.type === 'screen' && typeof m.turn === 'number' && Array.isArray(m.lines) && m.lines.every((l) => typeof l === 'string')) {
    if (m.wrapped === undefined) return { type: 'screen', turn: m.turn, lines: m.lines };
    if (!Array.isArray(m.wrapped) || !m.wrapped.every((n) => Number.isInteger(n))) return null;
    return { type: 'screen', turn: m.turn, lines: m.lines, wrapped: m.wrapped };
  }
  return null;
}
