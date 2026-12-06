import { ApiError } from './api';
import type { Session } from './session';

export type Gate = 'signed-out' | 'pending' | 'denied';

export function gateOf(e: unknown): Gate | null {
  if (!(e instanceof ApiError)) return null;
  if (e.status === 401) return 'signed-out';
  if (e.status === 403 && e.code === 'device_pending') return 'pending';
  if (e.status === 403 && e.code === 'device_denied') return 'denied';
  return null;
}

/** Which part of the app to show. An unreachable server (gate null) still shows the app, which says so itself. */
export function routeFor(session: Session | null, gate: Gate | null): 'sign-in' | 'waiting' | 'app' {
  if (!session || gate === 'signed-out') return 'sign-in';
  if (gate === 'pending' || gate === 'denied') return 'waiting';
  return 'app';
}

const sameSession = (a: Session | null, b: Session) => !!a && a.base === b.base && a.token === b.token;

/** The gate after the root layout's check for `session`: open (null) when it succeeded, the gate a refusal
 * names, and otherwise (no network, a timeout, a server failure) the gate it had for the same session: a
 * waiting device stays on the waiting screen. A session it has not checked yet goes in, and the app says
 * itself that TeamAI cannot be reached. */
export function gateAfter(previous: { session: Session | null; gate: Gate | null } | null, session: Session, error: unknown | null): Gate | null {
  if (error === null) return null;
  const gate = gateOf(error);
  if (gate !== null) return gate;
  return previous && sameSession(previous.session, session) ? previous.gate : null;
}

/** What the waiting screen does with one look: leave (let in, or the token is refused: the root layout
 * routes), show pending or denied, or stay as it is (TeamAI cannot be reached or failed). */
export function waitingStep(outcome: { ok: true } | { ok: false; error: unknown }): 'leave' | 'pending' | 'denied' | 'stay' {
  if (outcome.ok) return 'leave';
  const gate = gateOf(outcome.error);
  if (gate === 'signed-out') return 'leave';
  return gate ?? 'stay';
}

export function waitingText(gate: 'pending' | 'denied'): string {
  return gate === 'denied'
    ? 'The owner denied this device. Sign out to try another link.'
    : 'This device is waiting for the owner to press Allow in Settings → Devices.';
}
