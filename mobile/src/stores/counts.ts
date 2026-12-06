import * as SecureStore from 'expo-secure-store';
import { create } from 'zustand';
import { api } from '@/api';
import { startPolling } from '@/polling';
import { useWorkflows } from './workflows';

export const COUNTS_POLL_MS = 15_000;
const SEEN_KEY = 'teamai.filesSeen';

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

const latestStamp = (rows: unknown, field: string): number | null => {
  if (!Array.isArray(rows)) return null;
  const stamps = rows.map((r) => (r as Record<string, unknown>)?.[field]).filter((v): v is number => typeof v === 'number');
  return stamps.length ? Math.max(...stamps) : null;
};

/** One look at the server. Each request may fail alone: its count then keeps its last value. */
export async function loadCounts(): Promise<void> {
  const slugs = useWorkflows.getState().list.map((w) => w.slug);
  const [proposals, tickets, ...items] = await Promise.allSettled([
    api<{ status?: string }[]>('/api/proposals?status=pending'),
    api<{ status?: string }[]>('/api/tickets'),
    ...slugs.map((s) => api<unknown>(`/api/workflows/${s}/files`)),
    ...[...slugs, 'super'].map((s) => api<unknown>(`/api/workflows/${s}/shell`)),
  ]);
  const next: Partial<CountsState> = {};
  if (proposals.status === 'fulfilled') next.proposals = proposals.value.filter((p) => p.status === 'pending').length;
  if (tickets.status === 'fulfilled') next.tickets = tickets.value.filter((t) => t.status === 'open').length;
  const keys = [...slugs.map((s) => `${s}:files`), ...[...slugs, 'super'].map((s) => `${s}:shell`)];
  const newest: Stamps = { ...useCounts.getState().newest };
  items.forEach((r, i) => {
    if (r.status !== 'fulfilled') return;
    const stamp = latestStamp(r.value, keys[i].endsWith(':files') ? 'handed_at' : 'created_at');
    if (stamp === null) delete newest[keys[i]];
    else newest[keys[i]] = stamp;
  });
  const seen = useCounts.getState().seen ?? (await readSeen());
  useCounts.setState({ ...next, seen, newest, filesNew: isNew(newest, seen) });
}

/** The Files screen has shown what is there: the dot goes until something newer arrives. */
export async function markFilesSeen(): Promise<void> {
  const { newest, seen } = useCounts.getState();
  const now = { ...(seen ?? (await readSeen())), ...newest };
  useCounts.setState({ seen: now, filesNew: false });
  try {
    await SecureStore.setItemAsync(SEEN_KEY, JSON.stringify(now));
  } catch {
    // not remembered across launches
  }
}

let followers = 0;
let stopTimer: (() => void) | null = null;

/** Keeps the counts polled while at least one caller follows them. */
export function followCounts(): () => void {
  followers += 1;
  if (followers === 1) stopTimer = startPolling(() => void loadCounts(), COUNTS_POLL_MS);
  let done = false;
  return () => {
    if (done) return;
    done = true;
    followers -= 1;
    if (followers === 0) {
      stopTimer?.();
      stopTimer = null;
    }
  };
}
