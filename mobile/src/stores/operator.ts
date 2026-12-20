import { useEffect } from 'react';
import { create } from 'zustand';
import { api } from '@/api';
import { latest } from '@/latest';
import { reportFailure } from '@/authSignal';
import { startPolling } from '@/polling';

export const OPERATOR_POLL_MS = 5_000;

// The part of the web app's OperatorStatus (frontend/src/types.ts) that the app reads.
interface OperatorAnswer {
  agent: 'claude_code' | 'opencode' | 'codex';
  state: 'stopped' | 'starting' | 'idle' | 'busy' | 'disconnected';
  /** Present on current backends (the Operator's agent raises permission menus or not). */
  has_menus?: boolean;
  /** A permission prompt or a question is up; an older backend does not say. */
  waiting?: boolean;
}

/** The backend sends `has_menus`; an older one does not, and then only Claude Code has menus
 * (see `has_menus` in backend/app/operator/agents/). */
export function hasMenusFor(a: { agent: string; has_menus?: boolean }): boolean {
  return typeof a.has_menus === 'boolean' ? a.has_menus : a.agent === 'claude_code';
}

interface OperatorState {
  /** The workflow this state belongs to; null while nobody follows. */
  slug: string | null;
  running: boolean;
  state: OperatorAnswer['state'];
  /** A permission prompt or a question is up, as far as TeamAI knows. */
  waiting: boolean;
  agent: OperatorAnswer['agent'] | null;
  hasMenus: boolean;
  /** True once the first answer for this slug has arrived. */
  loaded: boolean;
  error: string | null;
  start: () => Promise<void>;
  stop: () => Promise<void>;
}

const idle = { running: false, state: 'stopped', waiting: false, agent: null, hasMenus: false, loaded: false, error: null } as const;
const fromAnswer = (a: OperatorAnswer) => ({
  running: a.state !== 'stopped',
  state: a.state,
  waiting: a.waiting === true,
  agent: a.agent,
  hasMenus: hasMenusFor(a),
  loaded: true,
});
const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** The start or stop in flight, if any: another tap meanwhile does nothing. Following ends forget it. */
let acting: object | null = null;

/** Every poll takes a ticket; so does an action's answer and every change of the followed slug.
 * An answer whose ticket is no longer the newest is dropped. */
const ticket = latest();

export const useOperatorStatus = create<OperatorState>((set, get) => {
  const act = async (verb: 'start' | 'stop') => {
    const slug = get().slug;
    if (!slug || acting) return; // a double tap: the first one's request is on its way
    const mine = {};
    acting = mine;
    try {
      const answer = await api<OperatorAnswer>(`/api/workflows/${encodeURIComponent(slug)}/operator/${verb}`, { method: 'POST' });
      if (get().slug !== slug) return;
      ticket();
      set({ ...fromAnswer(answer), error: null });
    } catch (e) {
      reportFailure(e);
      if (get().slug === slug) set({ error: message(e) });
    } finally {
      if (acting === mine) acting = null;
    }
  };
  return { slug: null, ...idle, start: () => act('start'), stop: () => act('stop') };
});

let followers = 0;
let epoch = 0;
let followed: string | null = null;
let stopTimer: (() => void) | null = null;

/** The look in flight for the followed slug, if any: a tick is skipped while it runs. Following
 * another slug forgets it, so a look hung on the old slug does not hold up the new one. */
let looking: object | null = null;

async function load(slug: string): Promise<void> {
  if (looking) return;
  const mine = {};
  looking = mine;
  const current = ticket();
  try {
    const answer = await api<OperatorAnswer>(`/api/workflows/${encodeURIComponent(slug)}/operator`);
    if (current() && followed === slug) useOperatorStatus.setState({ ...fromAnswer(answer), error: null });
  } catch (e) {
    reportFailure(e); // else keep the last state; the next poll tries again
  } finally {
    if (looking === mine) looking = null;
  }
}

function begin(slug: string): void {
  followed = slug;
  looking = null;
  ticket();
  useOperatorStatus.setState({ slug, ...idle });
  stopTimer = startPolling(() => void load(slug), OPERATOR_POLL_MS);
}

function end(): void {
  stopTimer?.();
  stopTimer = null;
  followed = null;
  looking = null;
  acting = null;
  ticket();
  useOperatorStatus.setState({ slug: null, ...idle });
}

/** Ends the poll whatever the followers say (sign-out). Their later unsubscribes do nothing. */
export function stopOperatorPolling(): void {
  epoch += 1;
  followers = 0;
  end();
}

/** Polls the Operator of one workflow (only the chosen one) while followed. The app follows one
 * slug at a time; following another slug moves the poll there. */
export function followOperator(slug: string): () => void {
  followers += 1;
  if (followed !== slug) {
    stopTimer?.();
    begin(slug);
  }
  const mine = epoch;
  let done = false;
  return () => {
    if (done || mine !== epoch) return;
    done = true;
    followers -= 1;
    if (followers === 0) end();
  };
}

/** Whether the first answer for `slug` has arrived. */
export function selectLoaded(slug: string | null): boolean {
  const s = useOperatorStatus.getState();
  return s.slug === slug && s.loaded;
}

/** The chosen workflow's Operator: `{ running, state, waiting, loaded, agent, hasMenus, error, start(), stop() }`. */
export function useOperator(slug: string | null) {
  useEffect(() => (slug ? followOperator(slug) : undefined), [slug]);
  const s = useOperatorStatus();
  const mine = s.slug === slug;
  return {
    running: mine && s.running,
    state: mine ? s.state : 'stopped',
    waiting: mine && s.waiting,
    loaded: mine && s.loaded,
    agent: mine ? s.agent : null,
    hasMenus: mine && s.hasMenus,
    error: mine ? s.error : null,
    start: s.start,
    stop: s.stop,
  };
}
