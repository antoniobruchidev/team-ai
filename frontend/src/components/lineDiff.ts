export interface DiffRow {
  left: string | null
  right: string | null
  kind: 'same' | 'del' | 'add'
}

/** A line diff by longest common subsequence; sides beyond a sane size show as one replacement. */
export function lineDiff(before: string, after: string): DiffRow[] {
  const a = before.split('\n')
  const b = after.split('\n')
  if (a.length * b.length > 4_000_000) {
    return [
      ...a.map((l): DiffRow => ({ left: l, right: null, kind: 'del' })),
      ...b.map((l): DiffRow => ({ left: null, right: l, kind: 'add' })),
    ]
  }
  const lcs = Array.from({ length: a.length + 1 }, () => new Array<number>(b.length + 1).fill(0))
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) {
      lcs[i][j] = a[i] === b[j] ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1])
    }
  }
  const rows: DiffRow[] = []
  let i = 0
  let j = 0
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) {
      rows.push({ left: a[i++], right: b[j++], kind: 'same' })
    } else if (j >= b.length || (i < a.length && lcs[i + 1][j] >= lcs[i][j + 1])) {
      rows.push({ left: a[i++], right: null, kind: 'del' })
    } else {
      rows.push({ left: null, right: b[j++], kind: 'add' })
    }
  }
  return rows
}
