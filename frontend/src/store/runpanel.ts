import { create } from 'zustand'

export const PANEL_TABS = ['Timeline', 'Log', 'Outputs', 'Cost', 'History'] as const
export type PanelTab = (typeof PANEL_TABS)[number]

interface RunPanelState {
  tab: PanelTab
  collapsed: boolean
  setTab: (tab: PanelTab) => void
  setCollapsed: (collapsed: boolean) => void
  /** Opens the panel on a tab (the no-limit banner's "Set a limit" opens History). */
  open: (tab: PanelTab) => void
}

export const useRunPanel = create<RunPanelState>()((set) => ({
  tab: 'Timeline',
  collapsed: false,
  setTab: (tab) => set({ tab }),
  setCollapsed: (collapsed) => set({ collapsed }),
  open: (tab) => set({ tab, collapsed: false }),
}))
