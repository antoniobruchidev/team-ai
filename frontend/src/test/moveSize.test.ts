import { describe, expect, it } from 'vitest'
import type { BodyFrame } from '../moves/bodyTracker'
import { toExampleData } from '../moves/load'

const CAP = 4 * 1024 * 1024
let seed = 12345
const rnd = () => ((seed = (seed * 1664525 + 1013904223) >>> 0) / 2 ** 32) * 2 - 1 // -1..1, the widest a number gets
const arr = (n: number) => Float32Array.from({ length: n }, rnd)
const frame = (i: number): BodyFrame => ({
  t: 1000 + i * 33.33333333,
  pose: arr(132),
  world: arr(99),
  hands: ['left', 'right'].map((side) => ({ id: side, side: side as 'left' | 'right', pts: arr(63) })),
  aspect: 4 / 3,
})
const frames = (n: number) => Array.from({ length: n }, (_, i) => frame(i))

describe('what a recording weighs on the wire', () => {
  it('ten examples of 120 frames with pose, world and both hands stay well under the 4 MB cap', () => {
    const body = { name: 'Wave', place: 'desktop', examples: Array.from({ length: 10 }, () => toExampleData(frames(120))) }
    const size = JSON.stringify(body).length
    expect(size).toBeLessThan(3.5 * 1024 * 1024)
    expect(size).toBeLessThan(CAP)
  })

  it('a 900-frame ordinary movement stays well under the cap', () => {
    const size = JSON.stringify({ example: toExampleData(frames(900)) }).length
    expect(size).toBeLessThan(3.5 * 1024 * 1024)
  })

  it('rounds to 4 decimals and keeps times from 0', () => {
    const e = toExampleData(frames(2))
    expect(e.frames.map((f) => f.t)).toEqual([0, 33.3333])
    for (const v of e.frames[0].pose ?? []) expect(Math.round(v * 1e4) / 1e4).toBe(v)
  })
})
