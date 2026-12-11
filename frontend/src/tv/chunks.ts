// The chunk codec for feed messages on the Cast channel (the phone's `mobile/src/cast/chunks.ts` speaks the same).
// A Cast message is at most 64 KB, so one JSON message travels as pieces
// `{"t":"c","id":…,"i":…,"n":…,"d":…}`; joined in `i` order, the `d`s are the message again.

/** Bytes one UTF-16 code unit costs inside a JSON string, escaping included (a surrogate at its worst: `\udxxx`). */
function cost(code: number): number {
  if (code === 0x22 || code === 0x5c) return 2 // \" and \\
  if (code < 0x20) return code === 0x08 || code === 0x09 || code === 0x0a || code === 0x0c || code === 0x0d ? 2 : 6
  if (code < 0x80) return 1
  if (code < 0x800) return 2
  if (code >= 0xd800 && code <= 0xdfff) return 6
  return 3
}

/** Splits `json` into pieces whose `d` is at most `max` characters and at most `max` bytes once escaped,
 * so every piece fits a Cast message. A message is always at least one piece. */
export function encodeChunks(json: string, id: string, max = 60_000): string[] {
  const parts: string[] = []
  let start = 0
  while (start < json.length || parts.length === 0) {
    let end = start
    let size = 0
    while (end < json.length && end - start < max) {
      const c = cost(json.charCodeAt(end))
      if (size + c > max) break
      size += c
      end++
    }
    parts.push(json.slice(start, end))
    start = end
  }
  return parts.map((d, i) => JSON.stringify({ t: 'c', id, i, n: parts.length, d }))
}

interface Chunk {
  t: 'c'
  id: string
  i: number
  n: number
  d: string
}

function asChunk(piece: string): Chunk | null {
  if (!piece.startsWith('{"t":"c"')) return null
  try {
    const c = JSON.parse(piece) as Partial<Chunk>
    const ok = typeof c.id === 'string' && Number.isInteger(c.i) && Number.isInteger(c.n) && typeof c.d === 'string'
    return ok && c.n! > 0 && c.i! >= 0 && c.i! < c.n! ? (c as Chunk) : null
  } catch {
    return null
  }
}

const MAX_PENDING = 8

/** Collects pieces per id, in any order; returns the whole message once its last piece arrives. */
export class ChunkJoiner {
  private pending = new Map<string, { n: number; got: number; parts: string[] }>()

  /** The whole JSON when `piece` completes a message, null while pieces are missing; anything that is not
   * a piece comes straight back. */
  push(piece: string): string | null {
    const c = asChunk(piece)
    if (!c) return piece
    let entry = this.pending.get(c.id)
    if (!entry || entry.n !== c.n) {
      entry = { n: c.n, got: 0, parts: new Array<string>(c.n) }
      this.pending.set(c.id, entry)
      // a message cut off mid-send (the phone switched or dropped) is never finished: keep only the newest few
      if (this.pending.size > MAX_PENDING) this.pending.delete(this.pending.keys().next().value!)
    }
    if (entry.parts[c.i] === undefined) entry.got++
    entry.parts[c.i] = c.d
    if (entry.got < entry.n) return null
    this.pending.delete(c.id)
    return entry.parts.join('')
  }
}
