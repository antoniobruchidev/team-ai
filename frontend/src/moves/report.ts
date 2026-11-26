import type { MoveReport } from './matcher'

/** What training found about one move, in plain words (none when it is fine). */
export function reportLines(r: MoveReport): string[] {
  if (r.usable < 2) return ["Can't fire yet: re-record it"]
  const lines = r.outlierExamples.map((i) => `Example ${i + 1} didn't fit and isn't used`)
  if (r.conflictsWithIdle) lines.push('Looks like your ordinary movement, so it may rarely fire')
  return lines
}
