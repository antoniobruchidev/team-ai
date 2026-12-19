import { create } from 'zustand';

type View = 'conversation' | 'terminal';

interface UiState {
  /** The super pane is open (the Super chip toggles it). */
  superOpen: boolean;
  toggleSuper: () => void;
  setSuperOpen: (open: boolean) => void;
  /** What each pane shows. Kept until the app closes or the owner signs out. */
  view: { operator: View; super: View };
  setView: (pane: 'operator' | 'super', view: View) => void;
}

export const initialUi = { superOpen: false, view: { operator: 'conversation', super: 'conversation' } } as const;

export const useUi = create<UiState>((set) => ({
  ...initialUi,
  toggleSuper: () => set((s) => ({ superOpen: !s.superOpen })),
  setSuperOpen: (superOpen) => set({ superOpen }),
  setView: (pane, view) => set((s) => ({ view: { ...s.view, [pane]: view } })),
}));
