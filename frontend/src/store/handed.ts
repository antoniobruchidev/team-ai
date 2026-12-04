import { createContext, useContext } from 'react'
import { create } from 'zustand'
import { api } from '../api/client'

export interface HandedFile {
  id: string
  title: string
  path: string
  kind: 'md' | 'text' | 'html' | 'image'
  size: number
  handed_at: number
}

interface HandedState {
  files: HandedFile[]
  /** Ids of the files whose window is open. */
  open: string[]
  load: (slug: string) => Promise<void>
  openFile: (id: string) => void
  /** Closes the window; the file stays listed. */
  hide: (id: string) => void
  /** Deletes the file on the server and drops it from both lists. */
  remove: (slug: string, id: string) => Promise<void>
  /** A file the Operator just handed over: listed first, window open. */
  received: (file: HandedFile) => void
}

/** One workflow's handed files. The Super window makes a second one of its own. */
export const createHanded = () =>
  create<HandedState>((set) => ({
  files: [],
  open: [],
  load: async (slug) => {
    const files = await api.handedFiles(slug)
    set({ files: [...files].sort((a, b) => b.handed_at - a.handed_at) })
  },
  openFile: (id) => set((s) => (s.open.includes(id) ? s : { open: [...s.open, id] })),
  hide: (id) => set((s) => ({ open: s.open.filter((x) => x !== id) })),
  remove: async (slug, id) => {
    await api.removeHandedFile(slug, id)
    set((s) => ({ files: s.files.filter((f) => f.id !== id), open: s.open.filter((x) => x !== id) }))
  },
  received: (file) =>
    set((s) => ({
      files: [file, ...s.files.filter((f) => f.id !== file.id)],
      open: s.open.includes(file.id) ? s.open : [...s.open, file.id],
    })),
}))

export type HandedStore = ReturnType<typeof createHanded>

/** The open workflow's files. */
export const useHanded = createHanded()

/** The store the surrounding components use: the workflow's, unless a window provides its own. */
export const HandedContext = createContext<HandedStore>(useHanded)
export const useHandedStore = () => useContext(HandedContext)
