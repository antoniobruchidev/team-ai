import { createContext, useContext } from 'react'
import { create } from 'zustand'

export type HandoffState = 'waiting' | 'running' | 'exited' | 'cancelled' | 'closed' | 'expired'

/** A command the Operator handed over. The bus, and a locked device, get `command`, `reason`, `cwd`
 * and `tail` as null (a locked device's rows also carry `locked: true`). */
export interface Handoff {
  id: string
  slug: string
  command: string | null
  reason: string | null
  cwd: string | null
  state: HandoffState
  exit: number | null
  created_at: number
  tail?: string | null
  locked?: boolean
}

/** `GET /api/shell/state`. `local`: this machine, which never needs an unlock. */
export interface ShellStatus {
  on: boolean
  local: boolean
  unlocked: boolean
  has_password: boolean
}

export const isLive = (s: HandoffState) => s === 'waiting' || s === 'running'

interface ShellStore {
  /** This device's unlock token. Page memory only: a reload, or the page hidden 30 s, ends it. */
  unlock: string | null
  /** The open workflow's handoffs, as the bus and list carry them. */
  handoffs: Handoff[]
  /** Ids whose window is open. */
  open: string[]
  status: ShellStatus | null
  setUnlock: (unlock: string | null) => void
  setStatus: (status: ShellStatus | null) => void
  /** The list from the server: a live handoff's window opens. */
  loaded: (handoffs: Handoff[]) => void
  /** A `shell_handoff` bus message: a new live handoff opens its window; a known one is updated. */
  received: (h: Handoff) => void
  hide: (id: string) => void
}

/** One workflow's handed commands (plus the device's unlock and status). */
export const createShell = () =>
  create<ShellStore>((set) => ({
  unlock: null,
  handoffs: [],
  open: [],
  status: null,
  // Locked means the command is not in page memory either: a lock strips what the unlock fetched.
  setUnlock: (unlock) =>
    set((s) =>
      unlock !== null
        ? { unlock }
        : { unlock, handoffs: s.handoffs.map((h) => ({ ...h, command: null, reason: null, cwd: null, tail: null })) },
    ),
  setStatus: (status) => set({ status }),
  loaded: (handoffs) =>
    set((s) => {
      // a window the owner hid stays hidden; one never seen before opens while it is live
      const fresh = handoffs.filter((h) => isLive(h.state) && !s.handoffs.some((x) => x.id === h.id))
      return {
        handoffs,
        open: [...new Set([...s.open.filter((id) => handoffs.some((h) => h.id === id)), ...fresh.map((h) => h.id)])],
      }
    }),
  received: (h) =>
    set((s) => {
      const known = s.handoffs.some((x) => x.id === h.id)
      return {
        handoffs: known ? s.handoffs.map((x) => (x.id === h.id ? h : x)) : [...s.handoffs, h],
        open: !known && isLive(h.state) && !s.open.includes(h.id) ? [...s.open, h.id] : s.open,
      }
    }),
  hide: (id) => set((s) => ({ open: s.open.filter((x) => x !== id) })),
}))

export type ShellStoreApi = ReturnType<typeof createShell>

/** The device: its unlock token and shell status, and the open workflow's handoffs. */
export const useShell = createShell()

/** The store the surrounding components keep handoffs in: the workflow's, unless a window provides its own.
 * `unlock` and `status` are the device's and are always read from `useShell`, never from this. */
export const ShellContext = createContext<ShellStoreApi>(useShell)
export const useHandoffStore = () => useContext(ShellContext)

/** Makes a handoff store follow the device's lock: when `useShell` locks, what it fetched is dropped too.
 * Returns the unsubscribe. */
export function followDeviceLock(store: ShellStoreApi): () => void {
  return useShell.subscribe((s, prev) => {
    if (prev.unlock !== null && s.unlock === null) {
      store.setState((x) => ({ handoffs: x.handoffs.map((h) => ({ ...h, command: null, reason: null, cwd: null, tail: null })) }))
    }
  })
}
