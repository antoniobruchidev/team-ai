// The shell unlock lives in memory only: never stored, never logged.
let held: string | null = null;

export function getUnlock(): string | null {
  return held;
}

export function setUnlock(t: string | null): void {
  held = t;
}
