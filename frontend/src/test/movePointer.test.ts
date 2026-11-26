import { describe, expect, it } from 'vitest'
import type { BodyFrame } from '../moves/bodyTracker'
import { createPointer, POINT_HOLD_MS, TAP_GRACE_MS } from '../moves/pointer'

type P = [number, number]

function hand(id: string, tip: P, ext = true): BodyFrame['hands'][number] {
  const pts = new Float32Array(63)
  pts[0] = 0.5
  pts[1] = 0.8
  pts[6 * 3] = 0.5
  pts[6 * 3 + 1] = 0.6
  pts[8 * 3] = tip[0]
  pts[8 * 3 + 1] = tip[1]
  if (!ext) {
    pts[8 * 3] = tip[0]
    pts[8 * 3 + 1] = 0.7
  }
  return { id, side: 'right', pts }
}

function frame(t: number, hands: BodyFrame['hands']): BodyFrame {
  return { t, pose: null, world: null, hands, aspect: 1 }
}

const TIP: P = [0.5, 0.3]

function run(p: ReturnType<typeof createPointer>, from: number, to: number, tip: P, ext = true, active = true) {
  let s = p.update(frame(from, [hand('a', tip, ext)]), active)
  for (let t = from + 33; t <= to; t += 33) s = p.update(frame(t, [hand('a', tip, ext)]), active)
  return s
}

describe('moves pointer', () => {
  it('the cursor is the index tip, not the thumb-index midpoint', () => {
    const s = createPointer().update(frame(0, [hand('a', [0.41, 0.33])]), true)
    expect(s.at!.x).toBeCloseTo(0.41)
    expect(s.at!.y).toBeCloseTo(0.33)
  })

  it('a steady fingertip holds after 500 ms, not before', () => {
    const p = createPointer()
    expect(run(p, 0, 466, TIP).held).toBeNull()
    const s = run(p, 499, POINT_HOLD_MS + 33, TIP)
    expect(s.held!.x).toBeCloseTo(0.5)
    expect(s.held!.y).toBeCloseTo(0.3)
  })

  it('moving away keeps the held point for the grace, then clears it', () => {
    const p = createPointer()
    const before = run(p, 0, 600, TIP).held
    // the tip keeps travelling (0.1 away at the start, then on), so no new hold forms
    const at = (t: number): P => [0.5, 0.4 + ((t - 633) / 33) * 0.01]
    let s = p.update(frame(633, [hand('a', at(633))]), true)
    for (let t = 666; t <= 633 + 500; t += 33) s = p.update(frame(t, [hand('a', at(t))]), true)
    expect(s.held).toEqual(before)
    for (let t = 633 + 533; t <= 633 + TAP_GRACE_MS + 33; t += 33) s = p.update(frame(t, [hand('a', at(t))]), true)
    expect(s.held).toBeNull()
  })

  it('a tap that bends the finger keeps the held point', () => {
    const p = createPointer()
    const before = run(p, 0, 600, TIP).held
    const s = run(p, 633, 933, [0.5, 0.33], false)
    expect(s.held).toEqual(before)
  })

  it('a hold elsewhere replaces the held point at once', () => {
    const p = createPointer()
    run(p, 0, 600, TIP)
    const s = run(p, 633, 633 + POINT_HOLD_MS + 33, [0.2, 0.2])
    expect(s.held!.x).toBeCloseTo(0.2)
    expect(s.held!.y).toBeCloseTo(0.2)
  })

  it('a bent index never starts a hold', () => {
    const s = run(createPointer(), 0, 1000, TIP, false)
    expect(s.held).toBeNull()
    expect(s.at).not.toBeNull()
  })

  it('inactive clears the held point and keeps the cursor', () => {
    const p = createPointer()
    expect(run(p, 0, 600, TIP).held).not.toBeNull()
    const s = p.update(frame(633, [hand('a', TIP)]), false)
    expect(s.held).toBeNull()
    expect(s.at).toEqual({ x: expect.closeTo(0.5), y: expect.closeTo(0.3) })
  })

  it('two pointing hands: the one already pointing keeps the cursor', () => {
    const p = createPointer()
    p.update(frame(0, [hand('b', [0.7, 0.3])]), true)
    const s = p.update(frame(33, [hand('a', [0.2, 0.3]), hand('b', [0.7, 0.3])]), true)
    expect(s.at!.x).toBeCloseTo(0.7)
  })
})
