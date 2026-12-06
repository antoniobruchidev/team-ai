import type { Target, VoiceState } from './flow';

/** A tap on the record button. While recording it always stops, whatever the current target is: the flow
 * stops the recording it started, so it is handed that recording's own target. Else it starts for the
 * current target, and does nothing without one. */
export function pressRecord(state: VoiceState, current: Target | null, tap: (t: Target) => void): void {
  const t = state.kind === 'recording' ? state.target : current;
  if (t) tap(t);
}

/** The target of the text on the review sheet, or null while no sheet shows. */
export function reviewTarget(state: VoiceState): Target | null {
  return state.kind === 'review' || state.kind === 'sending' ? state.target : null;
}
