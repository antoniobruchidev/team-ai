import { create } from 'zustand'
import { api } from '../api/client'
import type { Proposal } from '../types'

interface ApprovalsState {
  /** Proposals waiting for the owner: pending, and failed ones (an install that can be retried). */
  proposals: Proposal[]
  error: string | null
  /** The write approval whose dialog was put away; the node card brings it back. */
  hiddenWrite: number | null
  refresh: () => Promise<void>
  hideWrite: (approvalId: number) => void
  showWrite: () => void
}

export const useApprovals = create<ApprovalsState>((set) => ({
  proposals: [],
  error: null,
  hiddenWrite: null,

  refresh: async () => {
    try {
      const [pending, failed] = await Promise.all([api.proposals('pending'), api.proposals('failed')])
      set({ proposals: [...pending, ...failed].sort((a, b) => b.id - a.id), error: null })
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  hideWrite: (approvalId) => set({ hiddenWrite: approvalId }),
  showWrite: () => set({ hiddenWrite: null }),
}))
