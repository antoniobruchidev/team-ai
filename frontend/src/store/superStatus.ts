import { create } from 'zustand'
import { api } from '../api/client'
import type { SuperStatus } from '../types'

export const SUPER_POLL_MS = 5_000

interface SuperStatusState {
  /** The last `GET /api/super` answer (or an action's answer); null until the first one. */
  status: SuperStatus | null
  set: (status: SuperStatus) => void
}

/** The super-operator's status, shared by the Super button, its window and the dogs-out badges, so that a
 * page polls it once however many of them are mounted. */
export const useSuperStatus = create<SuperStatusState>((set) => ({
  status: null,
  set: (status) => {
    generation += 1 // a poll sent before this answer would bring back the state it replaced
    set({ status })
  },
}))

let followers = 0
let timer: ReturnType<typeof setInterval> | null = null
/** Bumped when the last follower leaves and when an action stores its answer: a load sent before either
 * is dropped when it answers. */
let generation = 0

async function load(): Promise<void> {
  const mine = generation
  try {
    const next = await api.superStatus()
    if (mine === generation && followers > 0) useSuperStatus.setState({ status: next })
  } catch {
    // the badges keep their last state; the window shows errors of its own actions
  }
}

/** Keep the status polled while at least one caller follows it; the returned function stops following.
 * The last one to stop ends the poll and forgets the status. */
export function followSuperStatus(): () => void {
  followers += 1
  if (followers === 1) {
    void load()
    timer = setInterval(() => void load(), SUPER_POLL_MS)
  }
  let done = false
  return () => {
    if (done) return
    done = true
    followers -= 1
    if (followers > 0) return
    if (timer !== null) clearInterval(timer)
    timer = null
    generation += 1
    useSuperStatus.setState({ status: null })
  }
}
