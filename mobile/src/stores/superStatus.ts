import { create } from 'zustand';
import { api, ApiError, SLOW_TIMEOUT_MS } from '@/api';
import { latest } from '@/latest';
import { reportFailure } from '@/authSignal';
import { startPolling } from '@/polling';
import { ensureUnlock, lapsed } from '@/unlock';
import { sameGeneration } from './generation';
import { useUi } from './ui';

export const SUPER_POLL_MS = 5_000;

// The part of the web app's SuperStatus (frontend/src/types.ts) that the app reads.
interface SuperAnswer {
  state: 'stopped' | 'starting' | 'idle' | 'busy' | 'disconnected';
  /** A permission prompt or a question is up; an older backend does not say. */
  waiting?: boolean;
  dogs?: boolean;
  dogs_blocked?: string | null;
}

interface SuperState {
  running: boolean;
  state: SuperAnswer['state'];
  /** A permission prompt or a question is up, as far as TeamAI knows. */
  waiting: boolean;
  /** The dogs-out switch: approvals in edit workflows go to the reviewer. */
  dogs: boolean;
  /** Why the switch cannot be turned on now; null when it can. */
  dogsBlocked: string | null;
  /** Nothing has answered yet. */
  loaded: boolean;
  /** An action's failure: "locked" when the shell must be unlocked first, else the server's message. */
  error: string | null;
  start: () => Promise<void>;
  stop: () => Promise<void>;
  setDogs: (on: boolean) => Promise<void>;
}

/** The action in flight, if any: another tap meanwhile does nothing. Sign-out forgets it. */
let acting: object | null = null;

/** Every poll and every action's answer takes a ticket: an answer whose ticket is no longer the
 * newest (an older poll, or one sent before an action's answer) is dropped. */
const ticket = latest();

const fromAnswer = (a: SuperAnswer) => ({
  running: a.state !== 'stopped',
  state: a.state,
  waiting: a.waiting === true,
  dogs: !!a.dogs,
  dogsBlocked: a.dogs_blocked ?? null,
  loaded: true,
});

const failure = (e: unknown) => (e instanceof ApiError && e.code === 'shell_locked' ? 'locked' : e instanceof Error ? e.message : String(e));

/** The super-operator's state, shared by the Super chip and its pane: it is polled once for the
 * whole app however many follow it. Starting it and letting the dogs out need the shell unlock:
 * they ask for the password first, and when the server says it lapsed they ask once more and retry once. */
export const useSuperStatus = create<SuperState>((set, get) => {
  /** One POST per tap. The only resend is after `shell_locked` (the server refused it, so nothing was
   * done), once, with a fresh unlock; a timeout is never sent again: it may have been applied. */
  const act = async (path: string, init: { json?: unknown; unlock?: boolean; timeoutMs?: number } = {}, reason?: string) => {
    if (acting) return; // a double tap: the first one's request is on its way
    const mine = {};
    acting = mine;
    try {
      await attempt(path, init, reason);
    } finally {
      if (acting === mine) acting = null;
    }
  };
  const attempt = async (path: string, init: { json?: unknown; unlock?: boolean; timeoutMs?: number }, reason?: string) => {
    const current = sameGeneration();
    const send = () => api<SuperAnswer>(path, { method: 'POST', ...init });
    // Signed out meanwhile: whatever comes back belongs to the old server and is dropped.
    const quiet = () => (current() ? set({ error: null }) : undefined);
    try {
      if (init.unlock && !(await ensureUnlock(reason))) return quiet(); // cancelled: nothing happens, no error
      if (!current()) return;
      let answer: SuperAnswer;
      try {
        answer = await send();
      } catch (e) {
        if (!(init.unlock && e instanceof ApiError && e.code === 'shell_locked') || !current()) throw e;
        lapsed();
        if (!(await ensureUnlock(reason))) return quiet();
        if (!current()) return;
        answer = await send();
      }
      if (!current()) return;
      ticket(); // polls sent before this answer are now stale
      set({ ...fromAnswer(answer), error: null });
    } catch (e) {
      reportFailure(e);
      if (current()) set({ error: failure(e) });
    }
  };
  return {
    running: false,
    state: 'stopped',
    waiting: false,
    dogs: false,
    dogsBlocked: null,
    loaded: false,
    error: null,
    start: () => act('/api/super/start', { unlock: true, timeoutMs: SLOW_TIMEOUT_MS }, 'to start the super-operator'),
    stop: async () => {
      await act('/api/super/stop');
      // Off: its pane goes too, and the Operator's under it shows. A failed stop keeps it, with the error.
      if (!get().running && get().error === null) useUi.getState().setSuperOpen(false);
    },
    setDogs: (on) => act('/api/super/dogs', on ? { json: { on }, unlock: true } : { json: { on } }, 'to let the dogs out'),
  };
});

let followers = 0;
let epoch = 0;
let stopTimer: (() => void) | null = null;

/** Ends the poll whatever the followers say (sign-out). Their later unsubscribes do nothing. */
export function stopSuperPolling(): void {
  epoch += 1;
  followers = 0;
  stopTimer?.();
  stopTimer = null;
  looking = null;
  acting = null;
  ticket();
}

export const initialSuperStatus = { running: false, state: 'stopped', waiting: false, dogs: false, dogsBlocked: null, loaded: false, error: null } as const;

/** The look in flight, if any: a tick is skipped while it runs. Ending the poll forgets it. */
let looking: object | null = null;

async function load(): Promise<void> {
  if (looking) return;
  const mine = {};
  looking = mine;
  const current = ticket();
  try {
    const answer = await api<SuperAnswer>('/api/super');
    if (current() && followers > 0) useSuperStatus.setState(fromAnswer(answer));
  } catch (e) {
    reportFailure(e); // else the chip keeps its last state; actions show their own errors
  } finally {
    if (looking === mine) looking = null;
  }
}

/** Keeps the status polled while at least one caller follows it; the returned function stops
 * following. The last one to stop ends the poll. */
export function followSuperStatus(): () => void {
  followers += 1;
  if (followers === 1) stopTimer = startPolling(() => void load(), SUPER_POLL_MS);
  const mine = epoch;
  let done = false;
  return () => {
    if (done || mine !== epoch) return;
    done = true;
    followers -= 1;
    if (followers > 0) return;
    stopTimer?.();
    stopTimer = null;
    looking = null;
    ticket();
  };
}
