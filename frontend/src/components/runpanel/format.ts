export const shortId = (id: string) => id.slice(0, 6)

export const fmtCost = (c: number | undefined) => `$${(c ?? 0).toFixed(c && c < 0.01 ? 4 : 2)}`

export function fmtDuration(ms: number | undefined): string {
  if (ms === undefined) return '–'
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`
}

export function fmtClock(tsSeconds: number): string {
  return new Date(tsSeconds * 1000).toLocaleTimeString([], { hour12: false })
}

export function fmtElapsed(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds))
  return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`
}
