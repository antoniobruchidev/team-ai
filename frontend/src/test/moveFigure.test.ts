import { describe, expect, it } from 'vitest'
import type { MoveFrameData } from '../api/client'
import { durationOf, figureOf, frameAt, HAND_LINES, POSE_LINES } from '../moves/figure'

const pose = (x: number, vis = 1, y = 0.5) => Array.from({ length: 33 }, () => [x, y, 0, vis]).flat()
const f = (t: number, o: Partial<MoveFrameData> = {}): MoveFrameData => ({ t, pose: pose(0.5), world: null, hands: [], ...o })

describe('the stick figure', () => {
  it('plays the frame whose time has come', () => {
    const frames = [f(0), f(100), f(200)]
    expect(frameAt(frames, 0)).toBe(frames[0])
    expect(frameAt(frames, 150)).toBe(frames[1])
    expect(frameAt(frames, 999)).toBe(frames[2])
    expect(frameAt([], 5)).toBeNull()
    expect(durationOf({ frames })).toBe(200)
  })

  it('draws the pose connections and the hand points', () => {
    const hand = { side: 'right' as const, pts: Array.from({ length: 63 }, (_, i) => (i % 3 === 2 ? 0 : 0.4)) }
    const fig = figureOf(f(0, { hands: [hand as never] }), 1, 100, 100)
    expect(fig.lines).toHaveLength(POSE_LINES.length + HAND_LINES.length)
    expect(fig.dots).toHaveLength(21)
    expect(fig.dots[0]).toEqual([40, 40])
  })

  it('leaves out unseen pose points, and a frame without a body draws only the hands', () => {
    expect(figureOf(f(0, { pose: pose(0.5, 0.1) }), 1, 100, 100).lines).toHaveLength(0)
    expect(figureOf(f(0, { pose: null }), 1, 100, 100)).toEqual({ lines: [], dots: [] })
  })

  it('keeps the camera aspect, centred', () => {
    // the bottom edge of a 2:1 image in a 100x100 box is 25 + 50 = 75 down, the right edge 100 across
    const fig = figureOf(f(0, { pose: pose(1, 1, 1) }), 2, 100, 100)
    expect(new Set(fig.lines.flatMap((l) => [l[1], l[3]]))).toEqual(new Set([75]))
    expect(new Set(fig.lines.flatMap((l) => [l[0], l[2]]))).toEqual(new Set([100]))
    // a 1:2 image is 50 wide, 25 in from the left
    expect(figureOf(f(0, { pose: pose(1, 1, 1) }), 0.5, 100, 100).lines[0][0]).toBe(75)
  })
})
