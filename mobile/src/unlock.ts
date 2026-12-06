import { create } from 'zustand';
import { api, ApiError, SLOW_TIMEOUT_MS } from '@/api';
import { hostOf } from './settings';
import { getUnlock, onUnlockChange, setUnlock } from './unlockToken';

// The one holder of the shell unlock. The token lives in unlockToken.ts (memory only, read by api.ts);
// this module is its only writer apart from sign-out. The password is never kept: it goes from the
// sheet into submitPassword, the request, and nowhere else.

// Wording follows the web's SHELL_MESSAGES (frontend/src/components/shell/ShellUnlock.tsx).
const MESSAGES: Record<string, string> = {
  shell_wrong: 'Wrong password.',
  shell_locked_out: 'This device is locked out after too many wrong passwords: clear it from the desktop (Settings → Devices).',
  shell_host_limit: 'Too many wrong passwords on this machine in the last hour: try again later.',
  shell_no_password: 'No shell password is set on the machine: run scripts/shell-password.sh there.',
  shell_no_device: 'Device approval is off, so there is no device to unlock.',
  shell_off: 'Shell handoffs are off on the machine.',
  shell_counters_corrupt:
    'The wrong-password counter file on the machine is damaged, so remote unlocks are refused: delete shell_unlock_failures.json there.',
  shell_counters_unwritable:
    'The wrong-password counter on the machine cannot be saved, so remote unlocks are refused: fix its ~/.config/harness folder.',
};

/** A refusal's plain sentence from the server's code, else the error's own text. */
export function refusalMessage(err: unknown): string {
  if (err instanceof ApiError && err.code && MESSAGES[err.code]) return MESSAGES[err.code];
  if (err instanceof Error && err.message) return err.message;
  return 'Could not unlock.';
}

interface UnlockState {
  /** An unlock is held. */
  held: boolean;
  /** The password sheet is open. */
  prompting: boolean;
  /** The password is being checked. */
  busy: boolean;
  /** The last refusal, shown under the field. */
  error: string | null;
  /** What the password is for, as the sheet says it ("to start the super-operator"); null when not given. */
  reason: string | null;
  ensure: (reason?: string) => Promise<boolean>;
  lock: () => Promise<void>;
  lapsed: () => void;
}

let waiters: Array<(ok: boolean) => void> = [];
// Bumped whenever a prompt ends (settle) or is reset: an answer that was requested under an older
// number belongs to a prompt, or a session, that is gone and is dropped.
let generation = 0;

function settle(ok: boolean): void {
  generation += 1;
  const all = waiters;
  waiters = [];
  useUnlock.setState({ prompting: false, busy: false, error: null, reason: null });
  all.forEach((resolve) => resolve(ok));
}

/** True at once when an unlock is held; else opens the sheet, which says `reason` (what follows the
 * unlock). Callers that ask while it is open share it and all get its outcome (true on unlock, false on
 * cancel); the sheet keeps the first caller's reason. */
export function ensureUnlock(reason?: string): Promise<boolean> {
  if (getUnlock()) return Promise.resolve(true);
  return new Promise<boolean>((resolve) => {
    waiters.push(resolve);
    // A caller joining an open sheet leaves the refusal and the reason it shows alone.
    if (!useUnlock.getState().prompting) useUnlock.setState({ prompting: true, error: null, reason: reason ?? null });
  });
}

/** The sheet's title and hint: which server the password is for, and what it will be used for. */
export function promptText(base: string | null, reason: string | null): { title: string; hint: string } {
  return {
    title: `Shell password for ${hostOf(base)}`,
    hint: reason ? `Type it ${reason}.` : 'Type the shell password for this machine.',
  };
}

/** Sends the password. A wrong one keeps the sheet open with the refusal; a good one holds the token. */
export async function submitPassword(password: string): Promise<void> {
  const s = useUnlock.getState();
  if (!s.prompting || s.busy) return;
  useUnlock.setState({ busy: true, error: null });
  const mine = generation;
  try {
    // Sent once: a timeout is shown as a refusal and the owner presses Unlock again if they want.
    const answer = await api<{ unlock: string }>('/api/shell/unlock', { method: 'POST', json: { password }, timeoutMs: SLOW_TIMEOUT_MS });
    if (mine !== generation) return; // cancelled or signed out meanwhile: the token just lapses
    setUnlock(answer.unlock);
    settle(true);
  } catch (e) {
    if (mine === generation) useUnlock.setState({ busy: false, error: refusalMessage(e) });
  }
}

/** Cancel, Back, or the app going to the background: an old prompt cannot complete an old action later. */
export function cancelUnlock(): void {
  settle(false);
}

/** Something got `shell_locked` or socket code 4423: the held unlock is gone, so the next ensure asks. */
export function lapsed(): void {
  setUnlock(null);
}

/** Ends the unlock on the server, then here, even when the call fails. */
export async function lockShell(): Promise<void> {
  if (!getUnlock()) return;
  try {
    await api('/api/shell/lock', { method: 'POST', unlock: true });
  } catch {
    // the server drops it after 10 idle minutes anyway
  } finally {
    setUnlock(null);
  }
}

/** Sign-out: forget the token and release anyone waiting on the sheet. */
export function resetUnlock(): void {
  setUnlock(null);
  settle(false);
}

export const useUnlock = create<UnlockState>(() => ({
  held: getUnlock() !== null,
  prompting: false,
  busy: false,
  error: null,
  reason: null,
  ensure: ensureUnlock,
  lock: lockShell,
  lapsed,
}));

onUnlockChange(() => useUnlock.setState({ held: getUnlock() !== null }));
