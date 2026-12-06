import { create } from 'zustand';
import { api, ApiError } from '@/api';
import { latest } from '@/latest';
import { reportFailure } from '@/authSignal';
import { startPolling } from '@/polling';
import { ensureUnlock, lapsed } from '@/unlock';

export const SUPER_POLL_MS = 5_000;

// The part of the web app's SuperStatus (frontend/src/types.ts) that the app reads.
interface SuperAnswer {
  state: 'stopped' | 'starting' | 'idle' | 'busy';
  dogs?: boolean;
  dogs_blocked?: string | null;
}

interface SuperState {
  running: boolean;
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

/** Every poll and every action's answer takes a ticket: an answer whose ticket is no longer the
 * newest (an older poll, or one sent before an action's answer) is dropped. */
const ticket = latest();

const fromAnswer = (a: SuperAnswer) => ({
  running: a.state !== 'stopped',
  dogs: !!a.dogs,
  dogsBlocked: a.dogs_blocked ?? null,
  loaded: true,
});

const failure = (e: unknown) => (e instanceof ApiError && e.code === 'shell_locked' ? 'locked' : e instanceof Error ? e.message : String(e));

/** The super-operator's state, shared by the Super chip and its pane: it is polled once for the
 * whole app however many follow it. Starting it and letting the dogs out need the shell unlock:
 * they ask for the password first, and when the server says it lapsed they ask once more and retry once. */
export const useSuperStatus = create<SuperState>((set) => {
  const act = async (path: string, init: { json?: unknown; unlock?: boolean } = {}) => {
    const send = () => api<SuperAnswer>(path, { method: 'POST', ...init });
    try {
      if (init.unlock && !(await ensureUnlock())) return set({ error: null }); // cancelled: nothing happens, no error
      let answer: SuperAnswer;
      try {
        answer = await send();
      } catch (e) {
        if (!(init.unlock && e instanceof ApiError && e.code === 'shell_locked')) throw e;
        lapsed();
        if (!(await ensureUnlock())) return set({ error: null });
        answer = await send();
      }
      ticket(); // polls sent before this answer are now stale
      set({ ...fromAnswer(answer), error: null });
    } catch (e) {
      reportFailure(e);
      set({ error: failure(e) });
    }
  };
  return {
    running: false,
    dogs: false,
    dogsBlocked: null,
    loaded: false,
    error: null,
    start: () => act('/api/super/start', { unlock: true }),
    stop: () => act('/api/super/stop'),
    setDogs: (on) => act('/api/super/dogs', on ? { json: { on }, unlock: true } : { json: { on } }),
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
  ticket();
}

export const initialSuperStatus = { running: false, dogs: false, dogsBlocked: null, loaded: false, error: null };

async function load(): Promise<void> {
  const current = ticket();
  try {
    const answer = await api<SuperAnswer>('/api/super');
    if (current() && followers > 0) useSuperStatus.setState(fromAnswer(answer));
  } catch (e) {
    reportFailure(e); // else the chip keeps its last state; actions show their own errors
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
    ticket();
  };
}
