import { answerCount } from './reach';
import { keepOpen } from './terminalFeed';

/** After this many closes that count, and no frame ever, TeamAI is taken not to have the path. */
const SILENT_CLOSES = 3;

/** Opens a conversation socket (`/ws/operator/{slug}/transcript` or the super-operator's) and keeps it
 * open as the terminal's. `onFrame` gets each frame parsed but unchecked. `onClosed` is the end for good:
 * the terminal's codes, or 0 when TeamAI answers but this socket never does (an older TeamAI). A close
 * counts towards that only if an API call was answered since the one before: a TeamAI that is down or
 * restarting says nothing about the path. So some API poll must run while the feed is open. */
export function connectTranscript(
  target: { path: string; unlock?: boolean },
  handlers: { onFrame(frame: unknown): void; onClosed(code: number): void },
): { close(): void; send(message: object): void } {
  let heard = false;
  let silent = 0;
  let answers = answerCount();
  const socket = keepOpen(target, {
    onMessage(data) {
      heard = true;
      if (typeof data !== 'string') return;
      let frame: unknown;
      try {
        frame = JSON.parse(data);
      } catch {
        return;
      }
      handlers.onFrame(frame);
    },
    givesUp() {
      const now = answerCount();
      if (now !== answers) silent += 1;
      answers = now;
      return !heard && silent >= SILENT_CLOSES;
    },
    onClosed: handlers.onClosed,
  });
  return { close: socket.close, send: (message) => socket.send(JSON.stringify(message)) };
}
