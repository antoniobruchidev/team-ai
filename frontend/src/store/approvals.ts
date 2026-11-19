import { create } from 'zustand'
import { api } from '../api/client'
import type { Proposal, TestRecord } from '../types'
import { useWorkflow } from './workflow'

interface ApprovalsState {
  /** Proposals waiting for the owner: pending, and failed ones (an install that can be retried). */
  proposals: Proposal[]
  /** Node tests waiting for the owner's approval, in every workflow. */
  waitingTests: TestRecord[]
  error: string | null
  /** Write approvals whose dialog was put away; a node card brings its own back. */
  hiddenWrites: number[]
  /** The write a node card asked to see, shown ahead of the others. */
  focusedWrite: number | null
  refresh: () => Promise<void>
  hideWrite: (approvalId: number) => void
  showWrite: (approvalId: number) => void
}

export const useApprovals = create<ApprovalsState>((set, get) => ({
  proposals: [],
  waitingTests: [],
  error: null,
  hiddenWrites: [],
  focusedWrite: null,

  refresh: async () => {
    try {
      const [pending, failed, waiting] = await Promise.all([
        api.proposals('pending'),
        api.proposals('failed'),
        (async () => (await api.waitingTests()).filter((t) => t.status === 'waiting'))().catch(() => null),
      ])
      const open = new Set([...pending, ...failed].map((p) => p.id))
      // One left the list: decided, on the canvas or the phone. An approval adds a library type or approves code.
      const settled = get().proposals.some((p) => !open.has(p.id))
      set({
        proposals: [...pending, ...failed].sort((a, b) => b.id - a.id),
        // a failed fetch keeps the last list rather than hiding tests that still wait
        ...(waiting ? { waitingTests: waiting.sort((a, b) => b.id - a.id) } : {}),
        error: null,
      })
      if (settled) void useWorkflow.getState().followApprovals()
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
