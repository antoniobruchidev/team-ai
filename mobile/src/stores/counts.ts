import * as SecureStore from 'expo-secure-store';
import { create } from 'zustand';
import { api } from '@/api';
import { reportFailure } from '@/authSignal';
import { latest } from '@/latest';
import { useReach } from '@/reach';
import { startPolling } from '@/polling';
import { sameGeneration } from './generation';
import { useWorkflows } from './workflows';

export const COUNTS_POLL_MS = 15_000;
export const SEEN_KEY = 'teamai.filesSeen';

type Stamps = Record<string, number>;

interface CountsState {
  proposals: number;
  tickets: number;
  /** A file or a shell command arrived that the Files screen has not shown yet. */
  filesNew: boolean;
  /** Per `<slug>:files` / `<slug>:shell`, the time of the newest item the owner has seen; null until read. */
  seen: Stamps | null;
  /** The same for what the server has now. */
  newest: Stamps;
}

export const useCounts = create<CountsState>(() => ({ proposals: 0, tickets: 0, filesNew: false, seen: null, newest: {} }));

/** The badge on a chip: nothing at 0, the number up to 9, `9+` above. */
export const badgeText = (n: number): string => (n <= 0 ? '' : n > 9 ? '9+' : String(n));

async function readSeen(): Promise<Stamps> {
  try {
    const raw = await SecureStore.getItemAsync(SEEN_KEY);
    const parsed: unknown = raw ? JSON.parse(raw) : {};
    return parsed && typeof parsed === 'object' ? (parsed as Stamps) : {};
  } catch {
    return {};
  }
}

const isNew = (newest: Stamps, seen: Stamps) => Object.keys(newest).some((k) => newest[k] > (seen[k] ?? -1));

const asList = (v: unknown): Record<string, unknown>[] => (Array.isArray(v) ? (v as Record<string, unknown>[]) : []);

const latestStamp = (rows: unknown, field: string): number | null => {
  const stamps = asList(rows)
    .map((r) => r?.[field])
    .filter((v): v is number => typeof v === 'number');
  return stamps.length ? Math.max(...stamps) : null;
};

/** The Files list and the shell commands are watched for the chosen workflow and for the super-operator only. */
const watched = (chosen: string | null): string[] => (chosen ? [chosen, 'super'] : ['super']);

/** Every look takes a ticket: an answer that is no longer the newest is dropped. */
const ticket = latest();
let inFlight = 0;

/** Whether a look at the counts also loads the workflow list: while it is empty (the app was launched
 * without network, so the list never came) or right after TeamAI could be reached again. */
export function reloadWorkflows(a: { empty: boolean; wasUnreachable: boolean; unreachable: boolean }): boolean {
  return a.empty || (a.wasUnreachable && !a.unreachable);
}

/** One look at the server. Each request may fail alone: its count then keeps its last value. */
export async function loadCounts(): Promise<void> {
  const current = ticket();
  inFlight += 1;
  const wasUnreachable = useReach.getState().unreachable;
  try {
    const slugs = watched(useWorkflows.getState().slug);
    const keys = [...slugs.map((s) => `${s}:files`), ...slugs.map((s) => `${s}:shell`)];
    const [proposals, tickets, ...items] = await Promise.allSettled([
      api<unknown>('/api/proposals?status=pending'),
      api<unknown>('/api/tickets'),
      // The slugs are the server's own list's (or `super`); encoded all the same, like every path the app builds.
      ...slugs.map((s) => api<unknown>(`/api/workflows/${encodeURIComponent(s)}/files`)),
      ...slugs.map((s) => api<unknown>(`/api/workflows/${encodeURIComponent(s)}/shell`)),
    ]);
    const failed = [proposals, tickets, ...items].find((r) => r.status === 'rejected');
    if (failed) reportFailure((failed as PromiseRejectedResult).reason);
    const seen = useCounts.getState().seen ?? (await readSeen());
    if (!current()) return;
    const workflows = useWorkflows.getState();
    if (reloadWorkflows({ empty: workflows.list.length === 0, wasUnreachable, unreachable: useReach.getState().unreachable })) {
      void workflows.load();
    }
    const next: Partial<CountsState> = {};
    if (proposals.status === 'fulfilled') next.proposals = asList(proposals.value).filter((p) => p.status === 'pending').length;
    if (tickets.status === 'fulfilled') next.tickets = asList(tickets.value).filter((t) => t.status === 'open').length;
    // Only the watched keys count: what an unwatched workflow held before is forgotten.
    const before = useCounts.getState().newest;
    const newest: Stamps = {};
    items.forEach((r, i) => {
      if (r.status === 'fulfilled') {
        const stamp = latestStamp(r.value, keys[i].endsWith(':files') ? 'handed_at' : 'created_at');
        if (stamp !== null) newest[keys[i]] = stamp;
      } else if (keys[i] in before) newest[keys[i]] = before[keys[i]];
    });
    useCounts.setState({ ...next, seen, newest, filesNew: isNew(newest, seen) });
  } finally {
    inFlight -= 1;
  }
}

/** The Files screen has shown what is there: the dot goes until something newer arrives. */
export async function markFilesSeen(): Promise<void> {
  const current = sameGeneration();
  const { newest, seen } = useCounts.getState();
  const now = { ...(seen ?? (await readSeen())), ...newest };
  if (!current()) return; // signed out meanwhile
  useCounts.setState({ seen: now, filesNew: false });
  try {
    await SecureStore.setItemAsync(SEEN_KEY, JSON.stringify(now));
  } catch {
    // not remembered across launches
  }
}

let followers = 0;
let epoch = 0;
let stopTimer: (() => void) | null = null;
let unwatch: (() => void) | null = null;

function endFollowing(): void {
  stopTimer?.();
  stopTimer = null;
  unwatch?.();
  unwatch = null;
}

/** Ends the poll whatever the followers say (sign-out). Their later unsubscribes do nothing. */
export function stopCountsPolling(): void {
  epoch += 1;
  followers = 0;
  endFollowing();
  ticket();
}

/** Keeps the counts polled while at least one caller follows them, and looks again at once when the
 * chosen workflow changes. A timer tick is skipped while the previous look is still going. */
export function followCounts(): () => void {
  followers += 1;
  if (followers === 1) {
    stopTimer = startPolling(() => {
      if (inFlight === 0) void loadCounts();
    }, COUNTS_POLL_MS);
    let slug = useWorkflows.getState().slug;
    unwatch = useWorkflows.subscribe((state) => {
      if (state.slug === slug) return;
      slug = state.slug;
      void loadCounts();
    });
  }
  const mine = epoch;
  let done = false;
  return () => {
    if (done || mine !== epoch) return;
    done = true;
    followers -= 1;
    if (followers === 0) endFollowing();
  };
}
