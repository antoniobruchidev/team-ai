import type { Target, VoiceState } from './flow';

/** A tap on the record button. While recording it always stops, whatever the current target is: the flow
 * stops the recording it started, so it is handed that recording's own target. Else it starts for the
 * current target, and does nothing without one. */
export function pressRecord(state: VoiceState, current: Target | null, tap: (t: Target) => void): void {
  const t = state.kind === 'recording' ? state.target : current;
  if (t) tap(t);
}

/** The target of the draft in the message box, or null while there is none. */
export function reviewTarget(state: VoiceState): Target | null {
  return state.kind === 'review' || state.kind === 'sending' ? state.target : null;
}

/** The empty box's hint: where a message would go, or why none can. */
export function boxHint(target: Target | null, superOpen: boolean): string {
  if (!target) return superOpen ? 'Super is not running' : 'Pick a workflow first';
  if (target.kind === 'answer') return target.json ? 'Your answer, as JSON: { }' : 'Your answer';
  return target.kind === 'super' ? 'Message Super' : 'Message the Operator';
}
