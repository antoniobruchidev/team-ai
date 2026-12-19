import { useReach } from './reach';
import { keepOpen } from './terminalFeed';

/** After this many closes in a row without any frame ever, TeamAI is taken not to have the path. */
const SILENT_CLOSES = 3;

/** Opens a conversation socket (`/ws/operator/{slug}/transcript` or the super-operator's) and keeps it
 * open as the terminal's. `onFrame` gets each frame parsed but unchecked. `onClosed` is the end for good:
 * the terminal's codes, or 0 when TeamAI answers but this socket never does (an older TeamAI). A close
 * while TeamAI can't be reached says nothing about the path, so it starts that count over. */
export function connectTranscript(
  target: { path: string; unlock?: boolean },
  handlers: { onFrame(frame: unknown): void; onClosed(code: number): void },
): { close(): void; send(message: object): void } {
  let heard = false;
  let silent = 0;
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
      silent = useReach.getState().unreachable ? 0 : silent + 1;
      return !heard && silent >= SILENT_CLOSES;
    },
    onClosed: handlers.onClosed,
  });
  return { close: socket.close, send: (message) => socket.send(JSON.stringify(message)) };
}
