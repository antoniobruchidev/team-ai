import { create } from 'zustand'
import { api } from '../api/client'
import type { TicketRow } from '../types'

interface TicketsState {
  rows: TicketRow[]
  error: string | null
  refresh: () => Promise<void>
  /** Asks GitHub about the sent tickets once, then loads the list; a failed ask still loads it. */
  sync: () => Promise<void>
}

export const useTickets = create<TicketsState>((set, get) => ({
  rows: [],
  error: null,
  refresh: async () => {
    try {
      set({ rows: await api.tickets(), error: null })
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },
  sync: async () => {
    try {
      await api.refreshTickets()
    } catch {
      // the list below still loads; the poller reports GitHub trouble on its own
    }
    await get().refresh()
  },
}))
