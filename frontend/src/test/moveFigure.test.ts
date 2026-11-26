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
    // 0.4 of the usable area is 0.1 + 0.4 * 0.8 = 0.42 of the whole camera image
    expect(fig.dots[0][0]).toBeCloseTo(42)
    expect(fig.dots[0][1]).toBeCloseTo(42)
  })

  it('draws the whole camera image, so arms in its outer margin stay in view', () => {
    // the usable area leaves 10% of the image on each side: its edges are -0.125 and 1.125
    const edge = (v: number) => figureOf(f(0, { pose: pose(v, 1, v) }), 1, 100, 100).lines.flat()
    expect(Math.min(...edge(-0.125))).toBeCloseTo(0)
    expect(Math.max(...edge(1.125))).toBeCloseTo(100)
  })

  it('leaves out unseen pose points, and a frame without a body draws only the hands', () => {
    expect(figureOf(f(0, { pose: pose(0.5, 0.1) }), 1, 100, 100).lines).toHaveLength(0)
    expect(figureOf(f(0, { pose: null }), 1, 100, 100)).toEqual({ lines: [], dots: [] })
  })

  it('keeps the camera aspect, centred', () => {
    // the bottom edge of a 2:1 image in a 100x100 box is 25 + 50 = 75 down, the right edge 100 across
    const fig = figureOf(f(0, { pose: pose(1.125, 1, 1.125) }), 2, 100, 100)
    for (const l of fig.lines) {
      expect(l[1]).toBeCloseTo(75)
      expect(l[0]).toBeCloseTo(100)
    }
    // a 1:2 image is 50 wide, 25 in from the left
    expect(figureOf(f(0, { pose: pose(1.125, 1, 1.125) }), 0.5, 100, 100).lines[0][0]).toBeCloseTo(75)
  })
})
