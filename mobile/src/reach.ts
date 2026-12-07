import { create } from 'zustand';

/** Whether TeamAI answered the last request. `api()` and `apiRaw()` set it: true on a network failure or
 * a timeout, false on any HTTP answer (a refusal is an answer). Sign-out puts it back to false. */
export const useReach = create<{ unreachable: boolean }>(() => ({ unreachable: false }));

export function setUnreachable(unreachable: boolean): void {
  if (useReach.getState().unreachable !== unreachable) useReach.setState({ unreachable });
}
