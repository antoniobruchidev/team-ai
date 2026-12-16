// The pure parts of push notifications (usePush.ts does the talking to the phone and the server).

const isObject = (x: unknown): x is Record<string, unknown> => typeof x === 'object' && x !== null;

/** The Expo project id the build carries (`extra.eas.projectId`), or null when there is none. */
export function projectId(extra: unknown): string | null {
  if (!isObject(extra) || !isObject(extra.eas)) return null;
  const id = extra.eas.projectId;
  return typeof id === 'string' && id ? id : null;
}

/** Push needs a project id in the build and a phone (not the web). */
export const pushAvailable = (extra: unknown, platform: string): boolean =>
  projectId(extra) !== null && (platform === 'android' || platform === 'ios');

/** What a tapped notification points at: the workflow, run and node it carries. */
export function tapTarget(data: unknown): { slug: string; runId: string; nodeId: string } | null {
  if (!isObject(data)) return null;
  const { slug, run_id: runId, node_id: nodeId } = data;
  if (typeof slug !== 'string' || typeof runId !== 'string' || typeof nodeId !== 'string') return null;
  return { slug, runId, nodeId };
}

/** A notification is hidden only while the app is open on the workflow it is about. */
export function shouldShow(data: unknown, appActive: boolean, pickedSlug: string | null): boolean {
  const slug = isObject(data) ? data.slug : undefined;
  return !(appActive && typeof slug === 'string' && slug === pickedSlug);
}

export const NOTIFICATIONS_OFF = "Notifications are off for TeamAI in the phone's settings.";

/** True the first time a notification id is seen in `handled` (which it then records): a tap is acted on once. */
export function firstTime(handled: Set<string>, id: string): boolean {
  if (handled.has(id)) return false;
  handled.add(id);
  return true;
}
