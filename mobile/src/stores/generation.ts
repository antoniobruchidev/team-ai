/** Which signed-in session the stores belong to: `resetStores` moves to the next one. An action takes
 * `current()` before it awaits anything and writes its answer only while that still holds, so an answer
 * from the old server cannot land in the emptied stores after sign-out. */
let n = 0;

export function nextGeneration(): void {
  n += 1;
}

export function sameGeneration(): () => boolean {
  const mine = n;
  return () => mine === n;
}
