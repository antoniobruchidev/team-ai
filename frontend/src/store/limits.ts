import { create } from 'zustand'
import { api } from '../api/client'
import type { Limits } from '../types'

interface LimitsState {
  slug: string | null
  limits: Limits | null
  /** Re-reads the workflow's limits; a failure keeps what was known. */
  load: (slug: string) => Promise<void>
  set: (slug: string, limits: Limits) => void
}

export const useLimits = create<LimitsState>()((set) => ({
  slug: null,
  limits: null,
  load: async (slug) => {
    try {
      const limits = await api.workflowLimits(slug)
      set({ slug, limits })
    } catch {
      // the banner is a hint; the editor still works without it
    }
  },
  set: (slug, limits) => set({ slug, limits }),
}))
