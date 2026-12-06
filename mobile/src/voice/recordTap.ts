import type { Target, VoiceState } from './flow';

/** The target a tap on the record button hands to the flow, or null when it must do nothing.
 * While recording a tap always stops, whatever the current target is: the flow stops the
 * recording it started, so it is handed that recording's own target. */
export function tapTarget(state: VoiceState, current: Target | null): Target | null {
  return state.kind === 'recording' ? state.target : current;
}
