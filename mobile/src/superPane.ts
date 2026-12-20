import type { AnswerTarget, Target } from './voice/flow';
import { cardKind, waitKey, type Wait } from './waits';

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

/** The card's node when its answer is a text or JSON, which the message box takes. */
export function answerTarget(wait: Wait | null, aside: boolean): AnswerTarget | null {
  const kind = wait && !aside ? cardKind(wait) : null;
  return wait && (kind === 'text' || kind === 'json') ? { kind: 'answer', key: waitKey(wait), name: wait.name, json: kind === 'json' } : null;
}

/** Where the message box sends the text: the Human input whose card is up, else the super-operator while its pane is open (none when it is
 * stopped), else the chosen workflow's Operator, or none. */
export function voiceTarget(a: { superOpen: boolean; running: boolean; slug: string | null; answering: AnswerTarget | null }): Target | null {
  if (a.answering) return a.answering;
  if (a.superOpen) return a.running ? { kind: 'super' } : null;
  return a.slug ? { kind: 'operator', slug: a.slug } : null;
}

export type PaneBody = 'loading' | 'stopped' | 'denied' | 'unlock' | 'terminal';

/** What fills the pane under its header. */
export function paneBody(a: { view: SuperView; loaded: boolean; closed: number | null }): PaneBody {
  if (!a.loaded) return 'loading';
  if (a.view === 'stopped') return 'stopped';
  if (a.closed === 4403) return 'denied';
  if (a.view === 'locked' || a.closed === 4423) return 'unlock';
  return 'terminal';
}

/** The terminal closed with 4423 and an unlock is held again (it came back another way, e.g. through Start):
 * the close is stale and the terminal wants a fresh socket. */
export const staleLock = (a: { closed: number | null; held: boolean }): boolean => a.closed === 4423 && a.held;

/** The store's error as the line under the header. */
export function errorLine(error: string | null): string | null {
  if (error === null) return null;
  return error === 'locked' ? 'Unlock the shell to do this' : error;
}
