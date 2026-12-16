import { expect, test } from 'vitest'
import { ChunkJoiner, encodeChunks } from './chunks'

// The literal vector Task 8's phone test uses too: about 260 KB of JSON with quotes, non-ASCII and escapes.
const BIG = JSON.stringify({
  type: 'snapshot',
  v: 1,
  nodes: Array.from({ length: 2000 }, (_, i) => ({ id: `n${i}`, title: `Node "${i}" ü ✓ 🎬`, text: `line\\${i}\n${'x'.repeat(80)}` })),
})

const bytes = (s: string) => new TextEncoder().encode(s).length

/** A fixed-seed shuffle, so the test is the same every run. */
function shuffled<T>(items: T[]): T[] {
  const out = [...items]
  let seed = 7
  for (let i = out.length - 1; i > 0; i--) {
    seed = (seed * 1103515245 + 12345) % 2 ** 31
    const j = seed % (i + 1)
    ;[out[i], out[j]] = [out[j], out[i]]
  }
  return out
}

test('a 200 KB message survives chunking in shuffled order, each piece under 64 KB', () => {
  expect(BIG.length).toBeGreaterThan(200_000)
  const pieces = encodeChunks(BIG, 'm1')
  expect(pieces.length).toBeGreaterThan(3)
  for (const p of pieces) {
    expect(bytes(p)).toBeLessThanOrEqual(64 * 1024)
    expect((JSON.parse(p) as { d: string }).d.length).toBeLessThanOrEqual(60_000)
  }
  const joiner = new ChunkJoiner()
  const order = shuffled(pieces)
  const results = order.map((p) => joiner.push(p))
  expect(results.slice(0, -1).every((r) => r === null)).toBe(true)
  expect(results.at(-1)).toBe(BIG)
})

test('a payload made only of quotes still fits a Cast message once escaped', () => {
  const quotes = '"'.repeat(200_000)
  const pieces = encodeChunks(quotes, 'q')
  for (const p of pieces) expect(bytes(p)).toBeLessThanOrEqual(64 * 1024)
  const joiner = new ChunkJoiner()
  let whole: string | null = null
  for (const p of pieces) whole = joiner.push(p) ?? whole
  expect(whole).toBe(quotes)
})

test('pieces of two ids interleaved join separately', () => {
  const a = 'a'.repeat(250)
  const b = 'b'.repeat(250)
  const pa = encodeChunks(a, 'A', 100)
  const pb = encodeChunks(b, 'B', 100)
  expect(pa).toHaveLength(3)
  const joiner = new ChunkJoiner()
  const got: string[] = []
  for (let i = 0; i < 3; i++) {
    for (const p of [pb[2 - i], pa[i]]) {
      const r = joiner.push(p)
      if (r !== null) got.push(r)
    }
  }
  expect(got.sort()).toEqual([a, b])
})

test('a short message is one piece; an empty one too', () => {
  expect(encodeChunks('{"type":"keepalive","v":1}', 'k')).toHaveLength(1)
  const empty = encodeChunks('', 'e')
  expect(empty).toHaveLength(1)
  expect(new ChunkJoiner().push(empty[0])).toBe('')
})

test('a message that is not a chunk passes straight through', () => {
  const joiner = new ChunkJoiner()
  expect(joiner.push('{"type":"keepalive","v":1}')).toBe('{"type":"keepalive","v":1}')
  expect(joiner.push('{"type":"relay"}')).toBe('{"type":"relay"}')
  expect(joiner.push('not json')).toBe('not json')
})
