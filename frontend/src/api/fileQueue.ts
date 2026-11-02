import { useCallback, useEffect, useRef, useState, type RefObject } from 'react'

/**
 * File downloads (previews, posters) wait here until the canvas data (workflow, runs, socket) has
 * loaded, then go out a few at a time: one per group (a Storage node) and a handful overall,
 * nodes on screen first, so big transfers never queue ahead of the small API calls.
 */
const PER_GROUP = 1
const IN_FLIGHT = 4

interface Job {
  group: string
  visible: boolean
  grant: () => void
}

let gateOpen = false
const waiting = new Set<Job>()
const active = new Map<string, number>()
let total = 0

function pump(): void {
  if (!gateOpen) return
  for (const wantVisible of [true, false]) {
    for (const job of waiting) {
      if (total >= IN_FLIGHT) return
      if (job.visible !== wantVisible || (active.get(job.group) ?? 0) >= PER_GROUP) continue
      waiting.delete(job)
      active.set(job.group, (active.get(job.group) ?? 0) + 1)
      total += 1
      job.grant()
    }
  }
}

/** The canvas data is in: let the queued files start. */
export function openFileGate(): void {
  gateOpen = true
  pump()
}

/** Hold files back again (tests). */
export function closeFileGate(): void {
  gateOpen = false
}

function release(group: string): void {
  const n = (active.get(group) ?? 1) - 1
  if (n <= 0) active.delete(group)
  else active.set(group, n)
  total = Math.max(0, total - 1)
  pump()
}

/** True while the element is on screen (always true where IntersectionObserver is missing). */
export function useInView<T extends Element>(): [RefObject<T | null>, boolean] {
  const ref = useRef<T | null>(null)
  const [inView, setInView] = useState(typeof IntersectionObserver === 'undefined')
  useEffect(() => {
    const el = ref.current
    if (!el || typeof IntersectionObserver === 'undefined') return
    const seen = new IntersectionObserver((entries) => setInView(entries.some((e) => e.isIntersecting)))
    seen.observe(el)
    return () => seen.disconnect()
  }, [])
  return [ref, inView]
}

/**
 * `url` once the gate is open and this group has a free slot, else undefined. Call `done` when the
 * file has loaded or failed so the next one in the group can start. Pass `enabled: false` to not queue.
 */
export function useQueuedSrc(url: string, group: string, visible: boolean, enabled = true) {
  const [src, setSrc] = useState<string | undefined>(undefined)
  const job = useRef<Job | null>(null)
  const granted = useRef(false)
  const seen = useRef(visible)
  seen.current = visible
  const done = useCallback(() => {
    if (!granted.current) return
    granted.current = false
    release(group)
  }, [group])

  useEffect(() => {
    if (!enabled) return
    const mine: Job = {
      group,
      visible: seen.current,
      grant: () => {
        granted.current = true
        setSrc(url)
      },
    }
    job.current = mine
    waiting.add(mine)
    pump()
    return () => {
      waiting.delete(mine)
      done()
      job.current = null
      setSrc(undefined)
    }
  }, [url, group, enabled, done])

  useEffect(() => {
    if (job.current && job.current.visible !== visible) {
      job.current.visible = visible
      pump()
    }
  }, [visible])

  return { src, done }
}
