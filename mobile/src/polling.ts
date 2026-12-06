import { AppState } from 'react-native';

const awake = () => AppState.currentState !== 'background' && AppState.currentState !== 'inactive';

/** Calls `tick` at once and then every `ms`, but not while the app is in the background: going
 * to the background stops the timer, coming back calls `tick` once at once and restarts it.
 * Returns the function that ends it all. */
export function startPolling(tick: () => void, ms: number): () => void {
  let timer: ReturnType<typeof setInterval> | null = null;
  const begin = () => {
    if (timer !== null) return;
    tick();
    timer = setInterval(tick, ms);
  };
  const pause = () => {
    if (timer !== null) clearInterval(timer);
    timer = null;
  };
  const sub = AppState.addEventListener('change', (state) => (state === 'active' ? begin() : pause()));
  if (awake()) begin();
  let done = false;
  return () => {
    if (done) return;
    done = true;
    pause();
    sub.remove();
  };
}
