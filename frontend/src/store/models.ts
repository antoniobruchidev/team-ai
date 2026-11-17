import { create } from 'zustand'
import { ApiError, api } from '../api/client'
import type { ModelsResponse, SettingsModels } from '../types'

const detail = (err: unknown): string => {
  if (err instanceof ApiError && typeof err.detail === 'string') return err.detail
  return err instanceof Error ? err.message : String(err)
}

interface ModelsState {
  data: SettingsModels | null
  /** What `GET /api/models` returns: the LLM node fields read it. */
  catalog: ModelsResponse | null
  error: string | null
  load: () => Promise<void>
  loadCatalog: () => Promise<void>
  /** Takes a write's response; sets `data` and refreshes `catalog`, or sets `error` and returns false. */
  apply: (p: Promise<SettingsModels>) => Promise<boolean>
}

let catalogInFlight: Promise<void> | null = null
let loadInFlight: Promise<void> | null = null

export const useModels = create<ModelsState>((set, get) => ({
  data: null,
  catalog: null,
  error: null,
  load: () => {
    loadInFlight ??= (async () => api.settingsModels())()
      .then((data) => set({ data, error: null }))
      .catch((err) => set({ error: detail(err) }))
      .finally(() => {
        loadInFlight = null
      })
    return loadInFlight
  },
  loadCatalog: () => {
    catalogInFlight ??= api
      .models()
      .then((catalog) => set({ catalog }))
      .catch(() => {}) // the fields fall back to free text; the next mount retries
      .finally(() => {
        catalogInFlight = null
      })
    return catalogInFlight
  },
  apply: async (p) => {
    try {
      const data = await p
      set({ data, error: null })
    } catch (err) {
      set({ error: detail(err) })
      return false
    }
    // a fetch already in flight may predate this write: wait it out, then ask again
    if (catalogInFlight) await catalogInFlight
    catalogInFlight = null
    await get().loadCatalog()
    return true
  },
}))
