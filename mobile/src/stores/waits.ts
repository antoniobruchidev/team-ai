import { useEffect } from 'react';
import { create } from 'zustand';
import { api, ApiError } from '@/api';
import { reportFailure } from '@/authSignal';
import { latest } from '@/latest';
import { startPolling } from '@/polling';
import { answerOutcome, cardKind, waitKey, type Wait } from '@/waits';
import { sameGeneration } from './generation';
import { useWorkflows } from './workflows';

export const WAITS_POLL_MS = 2_000;
export const NOTICE_MS = 3_000;

interface WaitsState {
  /** The workflow these waits belong to. */
  slug: string | null;
  /** Its waits the phone can answer, oldest first. */
  waits: Wait[];
  /** The owner pushed the card aside: the strip shows instead. */
  aside: boolean;
  sending: boolean;
  /** A short note shown for a few seconds in the strip's place ("Already answered"). */
  notice: string | null;
  /** The last answer's failure (not "gone"): the card stays and shows it. */
  error: string | null;
  /** The text typed for the current wait. */
  draft: string;
  poll: () => Promise<void>;
  /** Answers the current wait, only when its key is `key` (the wait the card showed). */
  answer: (value: unknown, key: string) => Promise<void>;
  setAside: (aside: boolean) => void;
  reveal: () => void;
  setDraft: (text: string) => void;
  appendDraft: (text: string) => void;
  reset: () => void;
}

/** The wait the card shows: the oldest the phone can answer. */
export function current(s: { waits: Wait[] }): Wait | null {
  return s.waits.find((w) => cardKind(w) !== null) ?? null;
}

const empty = { slug: null, waits: [], aside: false, sending: false, notice: null, error: null, draft: '' };

/** Keys of the last poll's answer: a key not among them is a new wait and brings the card back up. */
let lastKeys = new Set<string>();
/** Keys answered from here (sent or gone): hidden until the server stops listing them. */
let answered = new Set<string>();
let noticeTimer: ReturnType<typeof setTimeout> | null = null;

/** Every poll takes a ticket: an older poll's answer is dropped. */
const ticket = latest();

const keyOf = (w: Wait | null) => (w ? waitKey(w) : null);
const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

export const useWaits = create<WaitsState>((set, get) => {
  /** The waits shown from now on; the draft belongs to the current wait and goes when it changes. */
  const show = (waits: Wait[], extra: Partial<WaitsState> = {}) => {
    const before = keyOf(current(get()));
    const after = keyOf(current({ waits }));
    set({ waits, ...(before !== after ? { draft: '', error: null } : {}), ...extra });
  };

  const switchTo = (slug: string | null) => {
    lastKeys = new Set();
    answered = new Set();
    ticket();
    set({ ...empty, notice: get().notice, slug });
  };

  const note = (text: string) => {
    if (noticeTimer) clearTimeout(noticeTimer);
    set({ notice: text });
    noticeTimer = setTimeout(() => {
      noticeTimer = null;
      if (get().notice === text) set({ notice: null });
    }, NOTICE_MS);
  };

  return {
    ...empty,
    poll: async () => {
      const slug = useWorkflows.getState().slug;
      if (get().slug !== slug) switchTo(slug);
      if (!slug) return;
      const session = sameGeneration();
      const newest = ticket();
      let listed: Wait[];
      try {
        const body = await api<{ waits?: Wait[] }>(`/api/workflows/${encodeURIComponent(slug)}/waits`);
        listed = Array.isArray(body?.waits) ? body.waits : [];
      } catch (e) {
        reportFailure(e); // keep what is shown; the next poll tries again
        return;
      }
      // Signed out, an older poll, or another workflow picked meanwhile: the answer is not this one's.
      if (!session() || !newest() || useWorkflows.getState().slug !== slug || get().slug !== slug) return;
      const keys = new Set(listed.map(waitKey));
      answered = new Set([...answered].filter((k) => keys.has(k)));
      const waits = listed
        .filter((w) => cardKind(w) !== null && !answered.has(waitKey(w)))
        .sort((a, b) => a.since - b.since);
      const fresh = waits.some((w) => !lastKeys.has(waitKey(w)));
      lastKeys = keys;
      show(waits, fresh ? { aside: false } : {});
    },
    answer: async (value, key) => {
      const s = get();
      const w = current(s);
      // Another wait took the shown one's place (answered elsewhere): the new card stays, nothing is sent.
      if (!w || s.sending || waitKey(w) !== key) return;
      const slug = s.slug;
      const session = sameGeneration();
      set({ sending: true, error: null });
      let outcome: 'sent' | 'gone' | 'error' = 'sent';
      let failure: unknown = null;
      try {
        await api(`/api/runs/${encodeURIComponent(w.run_id)}/input`, { method: 'POST', json: { node_id: w.node_id, value, ...(w.iteration !== null ? { iteration: w.iteration } : {}) } });
      } catch (e) {
        failure = e;
        outcome = answerOutcome(e instanceof ApiError ? e.status : 0);
        if (outcome === 'error') reportFailure(e);
      }
      if (!session()) return; // signed out meanwhile: the stores were emptied
      if (get().slug !== slug) return set({ sending: false });
      if (outcome === 'error') return set({ sending: false, error: message(failure) });
      answered.add(key);
      show(
        get().waits.filter((x) => waitKey(x) !== key),
        { sending: false },
      );
      if (outcome === 'gone') note('Already answered');
    },
    setAside: (aside) => set({ aside }),
    reveal: () => set({ aside: false }),
    setDraft: (draft) => set({ draft }),
    appendDraft: (text) => set((s) => ({ draft: s.draft ? `${s.draft} ${text}` : text })),
    reset: () => {
      if (noticeTimer) clearTimeout(noticeTimer);
      noticeTimer = null;
      lastKeys = new Set();
      answered = new Set();
      ticket();
      set({ ...empty });
    },
  };
});

let stopTimer: (() => void) | null = null;
let unwatch: (() => void) | null = null;
let inFlight = 0;

const tick = async () => {
  inFlight += 1;
  try {
    await useWaits.getState().poll();
  } finally {
    inFlight -= 1;
  }
};

/** Ends the poll (sign-out, or leaving the app screens). */
export function stopWaitsPolling(): void {
  stopTimer?.();
  stopTimer = null;
  unwatch?.();
  unwatch = null;
}

/** Polls the picked workflow's waits every 2 s while the app is in the foreground; picking another
 * workflow looks at once. A tick is skipped while the previous look is still going. */
export function startWaitsPolling(): () => void {
  stopWaitsPolling();
  const stopMine = startPolling(() => {
    if (inFlight === 0) void tick();
  }, WAITS_POLL_MS);
  let slug = useWorkflows.getState().slug;
  const unwatchMine = useWorkflows.subscribe((state) => {
    if (state.slug === slug) return;
    slug = state.slug;
    void tick();
  });
  stopTimer = stopMine;
  unwatch = unwatchMine;
  return () => {
    if (stopTimer !== stopMine) return; // already ended or replaced
    stopWaitsPolling();
  };
}

/** Mounted once in the root layout: polls while signed in to the app screens (`active`). */
export function useWaitsPoll(active: boolean): void {
  useEffect(() => (active ? startWaitsPolling() : undefined), [active]);
}
