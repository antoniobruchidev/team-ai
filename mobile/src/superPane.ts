import type { Target } from './voice/flow';

export type SuperView = 'closed' | 'stopped' | 'locked' | 'terminal';

/** What the super pane shows. Watching needs the shell unlock, and no prompt opens by itself:
 * a running super-operator without a held unlock shows the Unlock to watch button. */
export function superView(a: { open: boolean; state: 'stopped' | 'running'; held: boolean }): SuperView {
  if (!a.open) return 'closed';
  if (a.state === 'stopped') return 'stopped';
  return a.held ? 'terminal' : 'locked';
}

export const dogsLabel = (dogs: boolean): 'Dogs out' | 'Dogs in' => (dogs ? 'Dogs out' : 'Dogs in');

/** The dogs switch. It is disabled, with the server's reason, only while it cannot be turned on
 * (that includes a stopped super-operator: the server's reason then says so); bringing them in is always allowed. */
export function dogsSwitch(a: { dogs: boolean; dogsBlocked: string | null }): {
  value: boolean;
  disabled: boolean;
  reason: string | null;
} {
  const blocked = !a.dogs && a.dogsBlocked !== null;
  return { value: a.dogs, disabled: blocked, reason: blocked ? a.dogsBlocked : null };
}

/** Where the record button sends the text: the super-operator while its pane is open. */
export function voiceTarget(a: { superOpen: boolean; slug: string | null }): Target | null {
  if (a.superOpen) return { kind: 'super' };
  return a.slug ? { kind: 'operator', slug: a.slug } : null;
}

/** The store's error as the line under the header. */
export function errorLine(error: string | null): string | null {
  if (error === null) return null;
  return error === 'locked' ? 'Unlock the shell to do this' : error;
}
