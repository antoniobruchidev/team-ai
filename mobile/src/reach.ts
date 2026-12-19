import { create } from 'zustand';

/** Whether TeamAI answered the last request. `api()` and `apiRaw()` set it: true on a network failure or
 * a timeout, false on any HTTP answer (a refusal is an answer). Sign-out puts it back to false. */
export const useReach = create<{ unreachable: boolean }>(() => ({ unreachable: false }));

export function setUnreachable(unreachable: boolean): void {
  if (useReach.getState().unreachable !== unreachable) useReach.setState({ unreachable });
}

let answers = 0;

/** Counts a 2xx answer, which only TeamAI itself gives: while it restarts, a proxy in front of it
 * answers 502 in its place, and that too leaves `unreachable` false. */
export function noteAnswer(): void {
  answers += 1;
}

/** How many such answers there have been since the app started. */
export const answerCount = (): number => answers;
