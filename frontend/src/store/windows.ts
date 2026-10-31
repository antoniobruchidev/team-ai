import { create } from 'zustand'

interface WindowsState {
  /** Node ids of the open Display windows, in opening order. */
  displays: string[]
  openDisplay: (nodeId: string) => void
  closeDisplay: (nodeId: string) => void
  ticketsOpen: boolean
  /** The leftover-storage dialog (the `Storage…` workflow menu item). */
  leftoverOpen: boolean
  setLeftoverOpen: (open: boolean) => void
  setTicketsOpen: (open: boolean) => void
}

export const useWindows = create<WindowsState>((set) => ({
  displays: [],
  openDisplay: (nodeId) => set((s) => (s.displays.includes(nodeId) ? s : { displays: [...s.displays, nodeId] })),
  closeDisplay: (nodeId) => set((s) => ({ displays: s.displays.filter((id) => id !== nodeId) })),
  ticketsOpen: false,
  leftoverOpen: false,
  setLeftoverOpen: (leftoverOpen) => set({ leftoverOpen }),
  setTicketsOpen: (ticketsOpen) => set({ ticketsOpen }),
}))
