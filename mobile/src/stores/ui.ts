import { create } from 'zustand';

interface UiState {
  /** The super pane is open (the Super chip toggles it). */
  superOpen: boolean;
  toggleSuper: () => void;
  setSuperOpen: (open: boolean) => void;
}

export const useUi = create<UiState>((set) => ({
  superOpen: false,
  toggleSuper: () => set((s) => ({ superOpen: !s.superOpen })),
  setSuperOpen: (superOpen) => set({ superOpen }),
}));
