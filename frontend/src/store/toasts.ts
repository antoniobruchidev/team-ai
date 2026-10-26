import { create } from 'zustand'

export interface Toast {
  id: number
  text: string
}

export interface ToastsState {
  items: Toast[]
  push: (text: string) => void
  dismiss: (id: number) => void
}

const TOAST_MS = 4000
let nextId = 1

export const useToasts = create<ToastsState>()((set, get) => ({
  items: [],
  push: (text) => {
    const id = nextId++
    set({ items: [...get().items, { id, text }] })
    setTimeout(() => get().dismiss(id), TOAST_MS)
  },
  dismiss: (id) => set({ items: get().items.filter((t) => t.id !== id) }),
}))
