import { create } from 'zustand'
import { api } from '../api/client'
import type { TicketRow } from '../types'

interface TicketsState {
  rows: TicketRow[]
  error: string | null
  refresh: () => Promise<void>
}

export const useTickets = create<TicketsState>((set) => ({
  rows: [],
  error: null,
  refresh: async () => {
    try {
      set({ rows: await api.tickets(), error: null })
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
    }
  },
}))
