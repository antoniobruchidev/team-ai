import { gateOf } from './gate';
import { recheckSession } from './session';

/** A failure that means the app must go back through the gate: signed out, or the device is
 * waiting for or denied by the owner. */
export const needsGate = (e: unknown): boolean => gateOf(e) !== null;

/** Pollers call this with every failure: those that need the gate make the root layout check
 * the session again (it then stops the app's polling by leaving the app screens). */
export function reportFailure(e: unknown): void {
  if (needsGate(e)) recheckSession();
}
