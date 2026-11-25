import { describe, expect, it } from 'vitest'
import {
  DRAG_THRESHOLD_PX,
  PINCH_CLOSE_RATIO,
  PINCH_RELEASE_RATIO,
  POINTER_SMOOTHING,
  REACQUIRE_JUMP_PX,
  TRACKING_LOSS_MS,
  createGestureRecognizer,
  type GestureAction,
  type GestureHand,
  type GestureRecognizer,
} from '../gestures/recognizer'

const OPEN = 1.0
const CLOSED = 0.1
const STEP_MS = 33

function hand(id: string, x: number, y: number, pinch: number): GestureHand {
  return { id, x, y, pinch }
}

/** Feeds frames at a fixed cadence and keeps every action for assertions. */
function rig() {
  const r: GestureRecognizer = createGestureRecognizer()
  let t = 1000
  const all: GestureAction[] = []
  const feed = (...hands: GestureHand[]) => {
    t += STEP_MS
    const out = r.update({ t, hands })
    all.push(...out)
    return out
  }
  /** Repeats one frame n times; with a still pointer the smoothing settles. */
  const hold = (n: number, ...hands: GestureHand[]) => {
    const out: GestureAction[] = []
    for (let i = 0; i < n; i++) out.push(...feed(...hands))
    return out
  }
  const gap = (ms: number) => {
    t += ms
    const out = r.update({ t, hands: [] })
    all.push(...out)
    return out
  }
  return { r, feed, hold, gap, all }
}

const types = (actions: GestureAction[]) =>
  actions.filter((a) => a.type !== 'cursor' && a.type !== 'cursorLost').map((a) => a.type)
const ofType = <T extends GestureAction['type']>(actions: GestureAction[], type: T) =>
  actions.filter((a): a is Extract<GestureAction, { type: T }> => a.type === type)

describe('gesture recognizer', () => {
  it('reports a cursor per visible hand, smoothing after the first frame', () => {
    const { feed } = rig()
    expect(feed(hand('L', 100, 50, OPEN), hand('R', 400, 60, OPEN))).toEqual([
      { type: 'cursor', hand: 'L', x: 100, y: 50, pinched: false },
      { type: 'cursor', hand: 'R', x: 400, y: 60, pinched: false },
    ])
    const [c] = feed(hand('L', 200, 50, OPEN))
    expect(c).toEqual({ type: 'cursor', hand: 'L', x: 100 + 100 * POINTER_SMOOTHING, y: 50, pinched: false })
  })

  it('uses separate close and release thresholds so jitter near the boundary does not toggle', () => {
    expect(PINCH_CLOSE_RATIO).toBeLessThan(PINCH_RELEASE_RATIO)
    const { feed, hold, all } = rig()
    hold(3, hand('R', 100, 100, OPEN))
    const between = (PINCH_CLOSE_RATIO + PINCH_RELEASE_RATIO) / 2
    // Hovering just above the close threshold from the open side never starts a pinch.
    for (let i = 0; i < 10; i++) {
      feed(hand('R', 100, 100, i % 2 ? PINCH_CLOSE_RATIO + 0.01 : PINCH_RELEASE_RATIO + 0.01))
    }
    expect(types(all)).toEqual([])
    feed(hand('R', 100, 100, PINCH_CLOSE_RATIO - 0.01))
    expect(types(all)).toEqual(['pinchStart'])
    // Jitter on both sides of the close threshold while held stays one pinch.
    for (let i = 0; i < 10; i++) {
      feed(hand('R', 100, 100, i % 2 ? PINCH_CLOSE_RATIO - 0.02 : between))
      feed(hand('R', 100, 100, PINCH_RELEASE_RATIO - 0.01))
    }
    expect(types(all)).toEqual(['pinchStart'])
    feed(hand('R', 100, 100, PINCH_RELEASE_RATIO + 0.01))
    expect(types(all)).toEqual(['pinchStart', 'tap', 'pinchRelease'])
  })

  it('turns a pinch with small pointer travel into a tap at the pinch-start position', () => {
    const { feed, hold, all } = rig()
    hold(3, hand('R', 300, 200, OPEN))
    const start = feed(hand('R', 300, 200, CLOSED))
    expect(ofType(start, 'pinchStart')).toEqual([{ type: 'pinchStart', hand: 'R', x: 300, y: 200 }])
    hold(5, hand('R', 300 + DRAG_THRESHOLD_PX / 2, 200, CLOSED))
    feed(hand('R', 300 + DRAG_THRESHOLD_PX / 2, 200, OPEN))
    expect(types(all)).toEqual(['pinchStart', 'tap', 'pinchRelease'])
    expect(ofType(all, 'tap')).toEqual([{ type: 'tap', hand: 'R', x: 300, y: 200 }])
  })

  it('turns a held pinch past the movement threshold into one drag start and one drop', () => {
    const { feed, hold, all } = rig()
    hold(3, hand('R', 100, 100, OPEN))
    feed(hand('R', 100, 100, CLOSED))
    hold(10, hand('R', 200, 140, CLOSED))
    feed(hand('R', 200, 140, OPEN))

    const kinds = types(all)
    expect(kinds.filter((k) => k === 'dragStart')).toHaveLength(1)
    expect(kinds.filter((k) => k === 'drop')).toHaveLength(1)
    expect(kinds).not.toContain('tap')
    expect(kinds).not.toContain('cancel')
    expect(kinds.indexOf('dragStart')).toBeLessThan(kinds.indexOf('drop'))
    expect(kinds.at(-1)).toBe('pinchRelease')

    const [ds] = ofType(all, 'dragStart')
    expect(ds.originX).toBe(100)
    expect(ds.originY).toBe(100)
    expect(Math.hypot(ds.x - 100, ds.y - 100)).toBeGreaterThan(DRAG_THRESHOLD_PX)
    expect(ofType(all, 'dragMove').length).toBeGreaterThan(0)
    const [drop] = ofType(all, 'drop')
    expect(drop.x).toBeCloseTo(200, 0)
    expect(drop.dx).toBeCloseTo(100, 0)
    expect(drop.dy).toBeCloseTo(40, 0)
  })

  it('cancels a drag with no drop when the hand disappears, then needs a fresh release', () => {
    const { feed, hold, gap, all } = rig()
    hold(3, hand('R', 100, 100, OPEN))
    feed(hand('R', 100, 100, CLOSED))
    hold(5, hand('R', 200, 100, CLOSED))
    expect(types(all)).toContain('dragStart')

    expect(gap(TRACKING_LOSS_MS / 2)).toEqual([]) // a short dropout is tolerated
    const lost = gap(TRACKING_LOSS_MS)
    expect(lost).toEqual([
      { type: 'cursorLost', hand: 'R' },
      { type: 'cancel', hand: 'R', reason: 'trackingLost', dragging: true },
    ])
    expect(types(all)).not.toContain('drop')
    expect(types(all)).not.toContain('pinchRelease')

    // Reacquired already pinched: smoothing restarts and nothing is accepted.
    const back = feed(hand('R', 500, 300, CLOSED))
    expect(back).toEqual([{ type: 'cursor', hand: 'R', x: 500, y: 300, pinched: false }])
    const before = all.length
    hold(5, hand('R', 600, 300, CLOSED))
    feed(hand('R', 600, 300, OPEN))
    expect(types(all.slice(before))).toEqual([])
    feed(hand('R', 600, 300, CLOSED))
    expect(types(all.slice(before))).toEqual(['pinchStart'])
  })

  it('keeps a drag through a dropout shorter than the tracking-loss window', () => {
    const { feed, hold, gap, all } = rig()
    hold(3, hand('R', 100, 100, OPEN))
    feed(hand('R', 100, 100, CLOSED))
    hold(5, hand('R', 200, 100, CLOSED))
    gap(TRACKING_LOSS_MS - 10)
    hold(2, hand('R', 220, 100, CLOSED))
    feed(hand('R', 220, 100, OPEN))
    expect(types(all)).not.toContain('cancel')
    expect(ofType(all, 'drop')).toHaveLength(1)
  })

  it('cancels a drag preview when a second hand pinches and reports zoom midpoint and separation', () => {
    const { feed, hold, all } = rig()
    hold(3, hand('L', 100, 200, OPEN), hand('R', 300, 200, OPEN))
    feed(hand('L', 100, 200, OPEN), hand('R', 300, 200, CLOSED))
    hold(5, hand('L', 100, 200, OPEN), hand('R', 400, 200, CLOSED))
    expect(types(all).slice(0, 2)).toEqual(['pinchStart', 'dragStart'])

    // Let R settle at 400 so the midpoint is exact.
    hold(20, hand('L', 100, 200, OPEN), hand('R', 400, 200, CLOSED))
    const z = feed(hand('L', 100, 200, CLOSED), hand('R', 400, 200, CLOSED))
    const zt = types(z)
    expect(zt).toEqual(['cancel', 'zoomStart'])
    expect(ofType(z, 'cancel')[0]).toEqual({ type: 'cancel', hand: 'R', reason: 'zoom', dragging: true })
    const [zs] = ofType(z, 'zoomStart')
    expect(zs.x).toBeCloseTo(250, 3)
    expect(zs.y).toBeCloseTo(200, 3)
    expect(zs.separation).toBeCloseTo(300, 3)

    // Spread in steps the tracker could really make (below REACQUIRE_JUMP_PX per frame).
    for (const x of [500, 600]) hold(10, hand('L', 100, 200, CLOSED), hand('R', x, 200, CLOSED))
    hold(30, hand('L', 100, 200, CLOSED), hand('R', 700, 200, CLOSED))
    const ups = ofType(all, 'zoomUpdate')
    const last = ups.at(-1)!
    expect(last.x).toBeCloseTo(400, 0)
    expect(last.separation).toBeCloseTo(600, 0)
    expect(last.scale).toBeCloseTo(2, 2)
    expect(types(all)).not.toContain('drop')
  })

  it('after a zoom, a pinch still closed produces no tap or drag until every pinch releases', () => {
    const { feed, hold, all } = rig()
    hold(3, hand('L', 100, 200, OPEN), hand('R', 300, 200, OPEN))
    feed(hand('L', 100, 200, CLOSED), hand('R', 300, 200, CLOSED))
    expect(types(all)).toEqual(['zoomStart'])

    // R lets go: the zoom ends, L stays closed and moves well past the drag threshold.
    const end = feed(hand('L', 100, 200, CLOSED), hand('R', 300, 200, OPEN))
    expect(types(end)).toEqual(['zoomEnd'])
    let mark = all.length
    const latched = hold(10, hand('L', 200, 200, CLOSED), hand('R', 300, 200, OPEN))
    // The ignored pinch is not shown as pinched.
    expect(ofType(latched, 'cursor').every((c) => !c.pinched)).toBe(true)
    feed(hand('L', 200, 200, OPEN), hand('R', 300, 200, OPEN))
    expect(types(all.slice(mark))).toEqual([])

    // Zoom again, then R re-grips while L stays closed: that is another zoom
    // (a ratchet), never a tap, and L's release afterwards is not a tap either.
    hold(3, hand('L', 100, 200, OPEN), hand('R', 300, 200, OPEN))
    feed(hand('L', 100, 200, CLOSED), hand('R', 300, 200, CLOSED))
    mark = all.length
    feed(hand('L', 100, 200, CLOSED), hand('R', 300, 200, OPEN))
    feed(hand('L', 100, 200, CLOSED), hand('R', 300, 200, CLOSED))
    feed(hand('L', 100, 200, OPEN), hand('R', 300, 200, CLOSED))
    feed(hand('L', 100, 200, OPEN), hand('R', 300, 200, OPEN))
    expect(types(all.slice(mark))).toEqual(['zoomEnd', 'zoomStart', 'zoomEnd'])

    // Everything open: a new pinch is accepted again.
    mark = all.length
    const again = feed(hand('L', 100, 200, CLOSED), hand('R', 300, 200, OPEN))
    expect(ofType(again, 'cursor').find((c) => c.hand === 'L')?.pinched).toBe(true)
    feed(hand('L', 100, 200, OPEN), hand('R', 300, 200, OPEN))
    expect(types(all.slice(mark))).toEqual(['pinchStart', 'tap', 'pinchRelease'])
  })

  it('ends a zoom when one of its hands is lost and stays latched while the other is closed', () => {
    const { feed, hold, all } = rig()
    hold(3, hand('L', 100, 200, OPEN), hand('R', 300, 200, OPEN))
    feed(hand('L', 100, 200, CLOSED), hand('R', 300, 200, CLOSED))
    let t = all.length
    for (let i = 0; i * STEP_MS <= TRACKING_LOSS_MS + STEP_MS; i++) feed(hand('L', 100, 200, CLOSED))
    expect(types(all.slice(t))).toEqual(['zoomEnd'])
    t = all.length
    hold(10, hand('L', 200, 200, CLOSED))
    feed(hand('L', 200, 200, OPEN))
    expect(types(all.slice(t))).toEqual([])
  })

  it('does not accept a pinch from a hand that first appears already closed', () => {
    const { feed, hold, all } = rig()
    hold(5, hand('R', 100, 100, CLOSED))
    expect(types(all)).toEqual([])
    feed(hand('R', 100, 100, OPEN))
    feed(hand('R', 100, 100, CLOSED))
    expect(types(all)).toEqual(['pinchStart'])
  })

  it('reset cancels an active drag, forgets the hands and requires a fresh release', () => {
    const { r, feed, hold, all } = rig()
    hold(3, hand('R', 100, 100, OPEN))
    feed(hand('R', 100, 100, CLOSED))
    hold(5, hand('R', 200, 100, CLOSED))
    expect(r.reset()).toEqual([
      { type: 'cancel', hand: 'R', reason: 'reset', dragging: true },
      { type: 'cursorLost', hand: 'R' },
    ])
    const mark = all.length
    hold(3, hand('R', 200, 100, CLOSED))
    expect(types(all.slice(mark))).toEqual([])
    expect(r.reset()).toEqual([{ type: 'cursorLost', hand: 'R' }])
    expect(r.reset()).toEqual([])
  })

  it('reset during a zoom ends the zoom', () => {
    const { r, feed, hold } = rig()
    hold(3, hand('L', 100, 200, OPEN), hand('R', 300, 200, OPEN))
    feed(hand('L', 100, 200, CLOSED), hand('R', 300, 200, CLOSED))
    expect(r.reset().map((a) => a.type)).toEqual(['zoomEnd', 'cursorLost', 'cursorLost'])
  })
  it('treats a pointer jump as a different hand: an id swap mid-drag cancels with no drop', () => {
    const { feed, hold, all } = rig()
    hold(3, hand('R', 100, 100, OPEN), hand('L', 600, 100, OPEN))
    feed(hand('R', 100, 100, CLOSED), hand('L', 600, 100, OPEN))
    hold(5, hand('R', 160, 100, CLOSED), hand('L', 600, 100, OPEN))
    expect(types(all)).toEqual(['pinchStart', 'dragStart', ...types(all).slice(2)])
    // The tracker swaps the ids: "R" is now reported where L was, still closed.
    const swap = feed(hand('R', 600, 100, CLOSED), hand('L', 160, 100, CLOSED))
    expect(swap.slice(0, 2)).toEqual([
      { type: 'cursorLost', hand: 'R' },
      { type: 'cancel', hand: 'R', reason: 'trackingLost', dragging: true },
    ])
    const mark = all.length
    hold(5, hand('R', 600, 100, CLOSED), hand('L', 160, 100, CLOSED))
    feed(hand('R', 600, 100, OPEN), hand('L', 160, 100, OPEN))
    expect(types(all)).not.toContain('drop')
    expect(types(all)).not.toContain('tap')
    expect(types(all.slice(mark))).toEqual([])
    // Smoothing restarted at the new spot instead of sliding across the canvas.
    const c = ofType(swap, 'cursor').find((a) => a.hand === 'R')!
    expect(c.x).toBe(600)
  })

  it('ends a zoom when both ids swap, with no collapsed-scale update', () => {
    const { feed, hold, all } = rig()
    hold(3, hand('L', 100, 200, OPEN), hand('R', 500, 200, OPEN))
    feed(hand('L', 100, 200, CLOSED), hand('R', 500, 200, CLOSED))
    const mark = all.length
    hold(5, hand('L', 500, 200, CLOSED), hand('R', 100, 200, CLOSED))
    expect(types(all.slice(mark))).toEqual(['zoomEnd'])
    for (const u of ofType(all, 'zoomUpdate')) expect(u.scale).toBeGreaterThan(0.9)
    expect(ofType(all, 'zoomEnd')[0].scale).toBeCloseTo(1, 5)
    expect(REACQUIRE_JUMP_PX).toBeLessThan(400)
  })

  it('a moving hand within REACQUIRE_JUMP_PX per frame keeps its drag', () => {
    const { feed, hold, all } = rig()
    hold(3, hand('R', 100, 100, OPEN))
    feed(hand('R', 100, 100, CLOSED))
    for (let x = 160; x <= 700; x += 60) feed(hand('R', x, 100, CLOSED))
    hold(10, hand('R', 700, 100, CLOSED))
    feed(hand('R', 700, 100, OPEN))
    expect(types(all)).not.toContain('cancel')
    expect(ofType(all, 'drop')[0].dx).toBeCloseTo(600, 0)
  })

  it('cancels a drag when frames stop and a late empty frame arrives', () => {
    const { feed, hold, gap, all } = rig()
    hold(3, hand('R', 100, 100, OPEN))
    feed(hand('R', 100, 100, CLOSED))
    hold(5, hand('R', 200, 100, CLOSED))
    const late = gap(5000)
    expect(types(late)).toEqual(['cancel'])
    expect(types(all)).not.toContain('drop')
  })

  it('a pinch right after a fast move stays a tap while the smoothed pointer catches up', () => {
    const { feed, hold, all } = rig()
    hold(3, hand('R', 100, 100, OPEN))
    for (let x = 160; x <= 400; x += 60) feed(hand('R', x, 100, OPEN))
    // Closes on the frame the hand stops; the smoothed cursor still lags behind.
    feed(hand('R', 400, 100, CLOSED))
    hold(10, hand('R', 400, 100, CLOSED))
    feed(hand('R', 400, 100, OPEN))
    expect(types(all)).toEqual(['pinchStart', 'tap', 'pinchRelease'])
  })

  it('treats a timestamp going backwards as no time elapsed', () => {
    const r = createGestureRecognizer()
    r.update({ t: 10_000, hands: [hand('R', 100, 100, OPEN)] })
    r.update({ t: 10_033, hands: [hand('R', 100, 100, CLOSED)] })
    r.update({ t: 10_066, hands: [hand('R', 200, 100, CLOSED)] })
    // A stale timestamp must not age the hand's last sighting...
    r.update({ t: 50, hands: [hand('R', 200, 100, CLOSED)] })
    // ...so a short gap after the latest real time is still a tolerated dropout.
    const out = r.update({ t: 10_066 + TRACKING_LOSS_MS - 10, hands: [] })
    expect(out.map((a) => a.type)).not.toContain('cancel')
    const later = r.update({ t: 10_066 + TRACKING_LOSS_MS + 40, hands: [hand('R', 200, 100, OPEN)] })
    expect(later.map((a) => a.type)).toContain('drop')
  })
})
