/** Overlapping async checks: each call returns a `current()` that turns false once a newer call is made. */
export function latest(): () => () => boolean {
  let n = 0;
  return () => {
    const mine = ++n;
    return () => mine === n;
  };
}
