import { create } from 'zustand'
import { api } from '../api/client'
import type { Proposal } from '../types'

interface ApprovalsState {
  /** Proposals waiting for the owner: pending, and failed ones (an install that can be retried). */
  proposals: Proposal[]
  error: string | null
  /** Write approvals whose dialog was put away; a node card brings its own back. */
  hiddenWrites: number[]
  /** The write a node card asked to see, shown ahead of the others. */
  focusedWrite: number | null
  refresh: () => Promise<void>
  hideWrite: (approvalId: number) => void
  showWrite: (approvalId: number) => void
}

export const useApprovals = create<ApprovalsState>((set) => ({
  proposals: [],
  error: null,
  hiddenWrites: [],
  focusedWrite: null,

  refresh: async () => {
    try {
      const [pending, failed] = await Promise.all([api.proposals('pending'), api.proposals('failed')])
      set({ proposals: [...pending, ...failed].sort((a, b) => b.id - a.id), error: null })
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },

  hideWrite: (approvalId) =>
    set((s) => ({
      hiddenWrites: s.hiddenWrites.includes(approvalId) ? s.hiddenWrites : [...s.hiddenWrites, approvalId],
      focusedWrite: s.focusedWrite === approvalId ? null : s.focusedWrite,
    })),
  showWrite: (approvalId) =>
    set((s) => ({ hiddenWrites: s.hiddenWrites.filter((id) => id !== approvalId), focusedWrite: approvalId })),
}))
