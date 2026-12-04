import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { superStatus: vi.fn() } }
})

import { api } from '../api/client'
import { followSuperStatus, SUPER_POLL_MS, useSuperStatus } from '../store/superStatus'
import type { SuperStatus } from '../types'

const status = (dogs: boolean): SuperStatus => ({
  state: 'idle', pid: 1, started_at: 1, channel: true, session_id: null, unread: 0, dogs, dogs_blocked: null,
})

function deferred<T>() {
  let resolve!: (v: T) => void
  const promise = new Promise<T>((r) => (resolve = r))
  return { promise, resolve }
}

/** Every follower a test opens, closed after it so the next test starts with none. */
let stops: (() => void)[] = []
const follow = () => {
  const stop = followSuperStatus()
  stops.push(stop)
  return stop
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.mocked(api.superStatus).mockReset().mockResolvedValue(status(true))
})
afterEach(() => {
  stops.forEach((s) => s())
  stops = []
  vi.useRealTimers()
})

describe('the shared super status', () => {
  it('three followers make one timer', async () => {
    follow()
    follow()
    follow()
    expect(vi.getTimerCount()).toBe(1)
    await vi.advanceTimersByTimeAsync(SUPER_POLL_MS)
    expect(api.superStatus).toHaveBeenCalledTimes(2) // the first load and one tick
    expect(useSuperStatus.getState().status?.dogs).toBe(true)
  })

  it('after the last unfollow nothing is called and the status is forgotten', async () => {
    const a = follow()
    const b = follow()
    await vi.advanceTimersByTimeAsync(0)
    expect(useSuperStatus.getState().status).not.toBeNull()
    a()
    expect(vi.getTimerCount()).toBe(1) // one follower left
    b()
    expect(vi.getTimerCount()).toBe(0)
    expect(useSuperStatus.getState().status).toBeNull()
    const calls = vi.mocked(api.superStatus).mock.calls.length
    await vi.advanceTimersByTimeAsync(SUPER_POLL_MS * 3)
    expect(api.superStatus).toHaveBeenCalledTimes(calls)
  })

  it('follow, unfollow, follow (StrictMode) leaves exactly one timer', async () => {
    const first = follow()
    first()
    follow()
    expect(vi.getTimerCount()).toBe(1)
    await vi.advanceTimersByTimeAsync(SUPER_POLL_MS)
    expect(api.superStatus).toHaveBeenCalledTimes(3) // two first loads, then one tick
  })

  it('a load answered after the last unfollow is dropped', async () => {
    const late = deferred<SuperStatus>()
    vi.mocked(api.superStatus).mockReturnValueOnce(late.promise)
    const stop = follow()
    stop()
    late.resolve(status(true))
    await vi.advanceTimersByTimeAsync(0)
    expect(useSuperStatus.getState().status).toBeNull()
  })

  it('a poll answered after an action stored its answer does not overwrite it', async () => {
    const stale = deferred<SuperStatus>()
    vi.mocked(api.superStatus).mockReturnValueOnce(stale.promise)
    follow() // the poll is sent: dogs still in
    useSuperStatus.getState().set(status(true)) // the switch's POST answered: dogs out
    stale.resolve(status(false))
    await vi.advanceTimersByTimeAsync(0)
    expect(useSuperStatus.getState().status?.dogs).toBe(true)
    vi.mocked(api.superStatus).mockResolvedValue(status(false))
    await vi.advanceTimersByTimeAsync(SUPER_POLL_MS) // a poll sent after it is read as usual
    expect(api.superStatus).toHaveBeenCalledTimes(2)
    expect(useSuperStatus.getState().status?.dogs).toBe(false)
  })
})
