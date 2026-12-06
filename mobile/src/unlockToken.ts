// The shell unlock lives in memory only: never stored, never logged.
let held: string | null = null;
const listeners = new Set<() => void>();

export function getUnlock(): string | null {
  return held;
}

export function setUnlock(t: string | null): void {
  if (held === t) return;
  held = t;
  listeners.forEach((fn) => fn());
}

/** Calls `fn` whenever the held unlock changes (set, lapsed, or cleared by sign-out). Returns the unsubscribe. */
export function onUnlockChange(fn: () => void): () => void {
  listeners.add(fn);
  return () => void listeners.delete(fn);
}
