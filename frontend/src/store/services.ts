import { create } from 'zustand'
import { ApiError, api } from '../api/client'
import type { ServicesResponse } from '../types'

const detail = (err: unknown): string => {
  if (err instanceof ApiError && typeof err.detail === 'string') return err.detail
  return err instanceof Error ? err.message : String(err)
}

interface ServicesState {
  data: ServicesResponse | null
  error: string | null
  load: () => Promise<void>
  /** Takes a write's response; sets `data`, or sets `error` and returns false. */
  apply: (p: Promise<ServicesResponse>) => Promise<boolean>
}

let loadInFlight: Promise<void> | null = null

export const useServices = create<ServicesState>((set) => ({
  data: null,
  error: null,
  load: () => {
    loadInFlight ??= (async () => api.services())()
      .then((data) => set({ data, error: null }))
      .catch((err) => set({ error: detail(err) }))
      .finally(() => {
        loadInFlight = null
      })
    return loadInFlight
  },
  apply: async (p) => {
    try {
      set({ data: await p, error: null })
      return true
    } catch (err) {
      set({ error: detail(err) })
      return false
    }
  },
}))
