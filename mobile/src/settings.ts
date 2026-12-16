import type { Mode, PhoneLanguage } from '@/voice/flow';

// What the Settings screen says and decides, apart from layout (app/settings.tsx draws it).

/** The attribution LICENSE-ADDITIONAL-TERMS.md requires, as the web's footer words it (frontend/src/components/Attribution.tsx). */
export const ATTRIBUTION_TEXT = 'Built on TeamAI by Antonio Bruchi';
export const ATTRIBUTION_URL = 'https://antoniobruchi.dev';

export const SIGN_OUT_QUESTION = 'Sign out of this server?';

/** Sign-out: this phone's push token is dropped first, then the unlock is ended on the server (`lock` clears
 * it here even when that call fails), then the session is forgotten. A failure of the first two does not stop the rest. */
export async function signOut(deps: {
  removeToken: () => Promise<void>;
  lock: () => Promise<void>;
  clear: () => Promise<void>;
}): Promise<void> {
  try {
    await deps.removeToken();
  } catch {
    // the token goes stale on the server and its next push is dropped
  }
  try {
    await deps.lock();
  } catch {
    // the session goes all the same
  }
  await deps.clear();
}
export const SHELL_IDLE_LINE = 'The shell password is asked again after 10 idle minutes.';

/** The server's address as shown: host and port only, never a path, a query, a login or the token. */
export function hostOf(base: string | null): string {
  if (!base) return 'Not signed in';
  const m = /^https?:\/\/(?:[^/@]*@)?([A-Za-z0-9.\-]+|\[[0-9A-Fa-f:.]+\])(:\d{1,5})?(?:[/?#]|$)/i.exec(base.trim());
  return m ? `${m[1]}${m[2] ?? ''}` : 'Unknown address';
}

/** The device state as the app knows it: a device id was issued at sign-in, or the server has no approval. The id itself is never shown. */
export function deviceLine(device: string | null): string {
  return device === null
    ? 'This server does not ask for device approval.'
    : 'This phone is registered as a device on this server.';
}

export type Choice<V> = { value: V; label: string; disabled: boolean };

/** `available`: null while the phone has not answered yet (nothing is disabled before it does). */
export function transcriptionChoices(available: boolean | null): Choice<Mode>[] {
  return [
    { value: 'machine', label: 'On my machine', disabled: false },
    { value: 'phone', label: 'On this phone', disabled: available === false },
  ];
}

export const NO_RECOGNISER = 'This phone has no speech recognition: use On my machine.';

export function transcriptionNote(mode: Mode, available: boolean | null): string {
  if (available === false) return NO_RECOGNISER;
  return mode === 'phone'
    ? "Your phone's own speech service turns your voice into text. Apple or Google may process the audio on their servers. Nothing goes to TeamAI until you press Send."
    : 'Your recording goes to your TeamAI and is turned into text there.';
}

/** The only languages the saved setting accepts (src/stores/prefs.ts), Italian first. */
export const LANGUAGES: { value: PhoneLanguage; label: string }[] = [
  { value: 'it-IT', label: 'Italian (it-IT)' },
  { value: 'en-US', label: 'English (en-US)' },
];

export const shellLine = (held: boolean): 'Unlocked' | 'Locked' => (held ? 'Unlocked' : 'Locked');

export const versionLine = (version: string | undefined): string => (version ? `Version ${version}` : 'Version unknown');

/** The language picker belongs to On this phone, and only where the phone has a recogniser (null: not known yet). */
export const showLanguagePicker = (mode: Mode, available: boolean | null): boolean => mode === 'phone' && available !== false;

export const TV_ADDRESS_LINE = 'Leave empty unless your TV can reach TeamAI over HTTPS.';
export const TV_ADDRESS_INVALID = 'Use an https:// address, for example https://tv.example.com.';

/** The TV address as saved: `https://host[:port]`, or null for none. A bare host gets `https://`; `http://`,
 * a path, a query or anything that is not a host (and port) gives null. */
export function normaliseTvAddress(input: string): string | null {
  const text = input.trim().replace(/\/+$/, '');
  if (!text) return null;
  const withScheme = /^[A-Za-z][A-Za-z0-9+.-]*:\/\//.test(text) ? text : `https://${text}`;
  const m = /^https:\/\/([A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?|\[[0-9A-Fa-f:.]+\])(:\d{1,5})?$/i.exec(withScheme);
  return m ? `https://${m[1].toLowerCase()}${m[2] ?? ''}` : null;
}
