import { create } from 'zustand'
import { api } from '../api/client'
import type { OperatorAgent, OperatorMode, OperatorStatus } from '../types'
import { useRun } from './run'

const POLL_MS = 3000

/** Spec §9.5: the hole in the mode switch until the operator has its own OS user (2b). Shown on
 * the operator node and in the terminal pane. */
export const MODE_LIMIT_2A =
  'In 2a the operator runs as your OS user: a session that deliberately reads the owner token past its deny rules becomes the owner.'

/** Shown when the session runs but its harness MCP server went away. */
export const DISCONNECTED_NOTE =
  'Its harness tools stopped answering, so wakes cannot reach it. Stop and start the operator.'

/** What bounds the operator: its own OS user when there is one, else the 2a hole. */
export const modeLimit = (status: OperatorStatus | null): string =>
  status?.os_user
    ? `Runs as ${status.os_user}: it cannot read your token files or the workflows directory. In edit it can still run code nodes, which run as you.`
    : MODE_LIMIT_2A

export const AGENT_LABEL: Record<OperatorAgent, string> = { claude_code: 'Claude Code', opencode: 'OpenCode' }

/** Shown in 2b (own OS user) for OpenCode, whose key sits in the server's environment. */
export const KEY_NOTE = "This Operator can read its provider's API key. Set a spending cap on it."

export interface OperatorState {
  status: OperatorStatus | null
  error: string | null
  /** The error came from a status poll, so the next poll that succeeds clears it. An error from
   * an action (Start, Stop, a mode or agent switch) stays until the next action. */
  errorFromPoll: boolean
  paneOpen: boolean
  load: (slug: string) => Promise<void>
  start: (slug: string) => Promise<void>
  stop: (slug: string) => Promise<void>
  setMode: (slug: string, mode: OperatorMode) => Promise<void>
  setAgent: (slug: string, agent: OperatorAgent, model: string) => Promise<boolean>
  acknowledge: (slug: string) => Promise<void>
  startPolling: (slug: string) => void
  stopPolling: () => void
  togglePane: () => void
}

let timer: ReturnType<typeof setInterval> | null = null

const message = (e: unknown) => (e instanceof Error ? e.message : String(e))
const cleared = { error: null, errorFromPoll: false }

export const useOperator = create<OperatorState>()((set, get) => {
  const act = async (call: () => Promise<OperatorStatus | void>, slug: string) => {
    try {
      const status = await call()
      set(status ? { status, ...cleared } : cleared)
      await get().load(slug)
    } catch (e) {
      set({ error: message(e), errorFromPoll: false })
    }
  }

  return {
    status: null,
    error: null,
    errorFromPoll: false,
    paneOpen: false,

    load: async (slug) => {
      try {
        const before = get().status?.open_escalations ?? 0
        const status = await api.operator(slug)
        set(get().errorFromPoll ? { status, ...cleared } : { status })
        // An acknowledgement after a run ended is stored without a stream to carry it.
        if (status.open_escalations < before) await useRun.getState().reload()
      } catch (e) {
        set({ error: message(e), errorFromPoll: true })
      }
    },

    start: async (slug) => {
      await act(() => api.startOperator(slug), slug)
      if (!get().error) set({ paneOpen: true }) // show the terminal as it boots
    },
    stop: (slug) => act(() => api.stopOperator(slug), slug),
    acknowledge: async (slug) => {
      const before = get().status?.open_escalations ?? 0
      await act(async () => void (await api.acknowledge(slug)), slug)
      // The reload above already ran when the status showed the drop.
      if (!get().error && (get().status?.open_escalations ?? 0) >= before) await useRun.getState().reload()
    },

    setMode: async (slug, mode) => {
      try {
        set({ status: await api.setOperatorMode(slug, mode), ...cleared })
      } catch (e) {
        set({ error: message(e), errorFromPoll: false })
      }
    },

    setAgent: async (slug, agent, model) => {
      try {
        set({ status: await api.setOperatorAgent(slug, agent, model), ...cleared })
        return true
      } catch (e) {
        set({ error: message(e), errorFromPoll: false })
        return false
      }
    },

    startPolling: (slug) => {
      get().stopPolling()
      timer = setInterval(() => void get().load(slug), POLL_MS)
    },

    stopPolling: () => {
      if (timer !== null) clearInterval(timer)
      timer = null
    },

    togglePane: () => set((s) => ({ paneOpen: !s.paneOpen })),
  }
})
