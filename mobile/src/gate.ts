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

export function waitingText(gate: 'pending' | 'denied'): string {
  return gate === 'denied'
    ? 'The owner denied this device. Sign out to try another link.'
    : 'This device is waiting for the owner to press Allow in Settings → Devices.';
}
