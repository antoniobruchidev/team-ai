/**
 * The moves pointer: the index fingertip as a cursor, with a deliberate-hold latch.
 * Platform-free: time comes from frame `t`.
 *
 * `at` is the tip of the pointing hand (index extended: tip farther from the wrist than the PIP
 * joint). With no extended index it is still the last pointing hand's tip while that hand is in
 * frame. `held` is set once the tip stays within POINT_RADIUS of where a hold began for
 * POINT_HOLD_MS (the mean tip over the hold). The timer runs only while the index is extended and
 * `active`. After the tip leaves the radius `held` stays for TAP_GRACE_MS; a new completed hold
 * replaces it at once; inactive clears it.
 */
import type { BodyFrame, BodyHand } from './bodyTracker'

export interface Point {
  x: number
  y: number
}

export const POINT_HOLD_MS = 500
export const POINT_RADIUS = 0.02
export const TAP_GRACE_MS = 600

export interface PointerState {
  at: Point | null
  held: Point | null
}

export interface Pointer {
  update(f: BodyFrame, active: boolean): PointerState
  reset(): void
}

const WRIST = 0
const INDEX_PIP = 6
const INDEX_TIP = 8

function extended(h: BodyHand, aspect: number): boolean {
  const d = (i: number) => Math.hypot((h.pts[i * 3] - h.pts[WRIST * 3]) * aspect, h.pts[i * 3 + 1] - h.pts[WRIST * 3 + 1])
  return d(INDEX_TIP) > d(INDEX_PIP)
}

const tipOf = (h: BodyHand): Point => ({ x: h.pts[INDEX_TIP * 3], y: h.pts[INDEX_TIP * 3 + 1] })
const dist = (a: Point, b: Point, aspect: number) => Math.hypot(a.x - b.x, (a.y - b.y) / aspect)

export function createPointer(): Pointer {
  let lastId: string | null = null
  let anchor: Point | null = null
  let start = 0
  let sum = { x: 0, y: 0 }
  let n = 0
  let done = false
  let held: Point | null = null
  let heldAnchor: Point | null = null
  let leftAt: number | null = null

  const clearHold = () => {
    anchor = null
    n = 0
    done = false
  }
  const clearHeld = () => {
    held = null
    heldAnchor = null
    leftAt = null
  }

  return {
    reset() {
      lastId = null
      clearHold()
      clearHeld()
    },
    update(f, active) {
      const aspect = f.aspect || 1
      const ext = f.hands.filter((h) => extended(h, aspect))
      let hand: BodyHand | undefined = ext.find((h) => h.id === lastId) ?? ext[0]
      const pointing = hand !== undefined
      if (!hand) hand = f.hands.find((h) => h.id === lastId) ?? f.hands[0]
      else lastId = hand.id
      const at = hand ? tipOf(hand) : null

      if (!active) {
        clearHold()
        clearHeld()
        return { at, held: null }
      }

      if (pointing && at) {
        if (!anchor || dist(at, anchor, aspect) > POINT_RADIUS) {
          anchor = at
          start = f.t
          sum = { x: 0, y: 0 }
          n = 0
          done = false
        }
        sum.x += at.x
        sum.y += at.y
        n++
        if (!done && f.t - start >= POINT_HOLD_MS) {
          done = true
          held = { x: sum.x / n, y: sum.y / n }
          heldAnchor = anchor
          leftAt = null
        }
      } else {
        clearHold()
      }

      if (held && heldAnchor) {
        if (at && dist(at, heldAnchor, aspect) <= POINT_RADIUS) leftAt = null
        else if (leftAt === null) leftAt = f.t
        if (leftAt !== null && f.t - leftAt >= TAP_GRACE_MS) clearHeld()
      }
      return { at, held }
    },
  }
}
