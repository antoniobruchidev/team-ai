import * as SecureStore from 'expo-secure-store';
import { create } from 'zustand';
import { api } from '@/api';
import { reportFailure } from '@/authSignal';
import { sameGeneration } from './generation';

export const WORKFLOW_KEY = 'teamai.workflow';

// Copied from the web app's WorkflowListItem (frontend/src/types.ts).
export interface WorkflowListItem {
  slug: string;
  name: string;
  updated_at: string;
  operator: boolean;
  run: 'running' | 'waiting' | 'paused' | null;
  source: 'user' | 'example';
  has_example: boolean;
  /** A node of it waits for the owner (Human input, Picker, Display with buttons). */
  waiting_for_you?: boolean;
}

interface WorkflowsState {
  list: WorkflowListItem[];
  slug: string | null;
  load: () => Promise<void>;
  pick: (slug: string) => Promise<void>;
}

async function remembered(): Promise<string | null> {
  try {
    return await SecureStore.getItemAsync(WORKFLOW_KEY);
  } catch {
    return null;
  }
}

/** Which workflow the app shows. The choice is remembered across launches; one that no longer
 * exists gives way to the first workflow. */
export const useWorkflows = create<WorkflowsState>((set, get) => ({
  list: [],
  slug: null,
  load: async () => {
    const current = sameGeneration();
    let list: WorkflowListItem[];
    try {
      list = await api<WorkflowListItem[]>('/api/workflows');
    } catch (e) {
      reportFailure(e);
      return; // keep what is shown; the next load tries again
    }
    const has = (s: string | null): s is string => !!s && list.some((w) => w.slug === s);
    let slug = get().slug;
    if (!has(slug)) {
      const saved = await remembered();
      slug = has(saved) ? saved : (list[0]?.slug ?? null);
    }
    if (current()) set({ list, slug }); // else signed out meanwhile: the old server's list is dropped
  },
  pick: async (slug) => {
    if (!get().list.some((w) => w.slug === slug)) return;
    set({ slug });
    try {
      await SecureStore.setItemAsync(WORKFLOW_KEY, slug);
    } catch {
      // not remembered this time; the pick still holds for this launch
    }
  },
}));
