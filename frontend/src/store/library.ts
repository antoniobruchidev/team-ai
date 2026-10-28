import { create } from 'zustand'
import { api } from '../api/client'
import type { LibraryRow } from '../types'

interface LibraryState {
  rows: LibraryRow[]
  error: string | null
  refresh: () => Promise<void>
}

/** GET /api/library: every version with its secrets' state and the workflows using it. */
export const useLibrary = create<LibraryState>((set) => ({
  rows: [],
  error: null,
  refresh: async () => {
    try {
      set({ rows: await api.library(), error: null })
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },
}))
