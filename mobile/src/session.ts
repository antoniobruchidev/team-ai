import * as SecureStore from 'expo-secure-store';
import { setUnlock } from './unlockToken';

export type Session = { base: string; token: string; device: string | null };

const KEY = 'teamai.session';

// undefined = not read from secure storage yet; null = read, none stored.
let cache: Session | null | undefined;
const listeners = new Set<() => void>();

function announce(): void {
  listeners.forEach((fn) => fn());
}

/** Calls `fn` whenever the session is saved, cleared or asked to be re-checked. Returns the unsubscribe. */
export function onSessionChange(fn: () => void): () => void {
  listeners.add(fn);
  return () => void listeners.delete(fn);
}

/** Asks whoever routes between screens to look at the session and the device state again. */
export function recheckSession(): void {
  announce();
}

function valid(v: unknown): v is Session {
  const s = v as Session | null;
  return (
    !!s &&
    typeof s.base === 'string' &&
    typeof s.token === 'string' &&
    (s.device === null || typeof s.device === 'string')
  );
}

export async function loadSession(): Promise<Session | null> {
  if (cache !== undefined) return cache;
  let found: Session | null = null;
  try {
    const raw = await SecureStore.getItemAsync(KEY);
    const parsed: unknown = raw ? JSON.parse(raw) : null;
    found = valid(parsed) ? parsed : null;
  } catch {
    found = null;
  }
  cache = found;
  return found;
}

/** The session already loaded, for code that cannot wait (socketUrl). null before the first loadSession. */
export function cachedSession(): Session | null {
  return cache ?? null;
}

export async function saveSession(s: Session): Promise<void> {
  await SecureStore.setItemAsync(KEY, JSON.stringify(s));
  // A shell unlock belongs to one server and token: never carry it over to another.
  if (cache?.base !== s.base || cache?.token !== s.token) setUnlock(null);
  cache = s;
  announce();
}

export async function clearSession(): Promise<void> {
  await SecureStore.deleteItemAsync(KEY);
  cache = null;
  setUnlock(null);
  announce();
}
