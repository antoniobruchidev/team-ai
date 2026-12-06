/// <reference lib="dom" />
// The page inside the app's terminal web view. It only draws: the app owns the socket and
// hands over the bytes. No token reaches this page and it makes no network request.
// Bundled by scripts/build-terminal-html.mjs into src/terminalHtml.ts.
import { Terminal } from '@xterm/xterm';
import { colors } from '../src/theme';

/** App -> page, delivered by `window.__teamaiTerminal(msg)` through injectJavaScript. */
export type ToPage =
  | { type: 'size'; cols: number; rows: number }
  | { type: 'data'; data: string } // base64
  | { type: 'reset' };

/** Page -> app, through window.ReactNativeWebView.postMessage. */
export type FromPage = { type: 'ready' } | { type: 'screen'; lines: string[] };

declare global {
  interface Window {
    __teamaiTerminal?: (msg: ToPage) => void;
    ReactNativeWebView?: { postMessage: (data: string) => void };
  }
}

const FONT = 'Menlo, "DejaVu Sans Mono", "Droid Sans Mono", monospace';
const MAX_FONT = 14;
const MIN_FONT = 3;
const SCREEN_EVERY_MS = 250; // at most 4 screens a second

function post(msg: FromPage): void {
  window.ReactNativeWebView?.postMessage(JSON.stringify(msg));
}

function decode(b64: string): Uint8Array {
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return bytes;
}

const term = new Terminal({
  cols: 80,
  rows: 24,
  disableStdin: true,
  cursorBlink: false,
  scrollback: 5000,
  fontFamily: FONT,
  fontSize: MAX_FONT,
  theme: { background: colors.bg, foreground: colors.text, cursor: colors.text },
  // OSC 8 links do nothing: the default asks, then opens a window.
  linkHandler: { activate: () => {} },
});
document.documentElement.style.background = colors.bg;
const host = document.getElementById('term')!;
term.open(host);

// Read-only: the hidden textarea never takes focus, so no keyboard comes up on a tap.
const ta = term.textarea;
if (ta) {
  ta.readOnly = true;
  ta.tabIndex = -1;
  ta.setAttribute('inputmode', 'none');
  ta.addEventListener('focus', () => ta.blur());
}

/** Width of one monospace cell per pixel of font size. */
function cellRatio(): number {
  const ctx = document.createElement('canvas').getContext('2d');
  if (!ctx) return 0.6;
  ctx.font = `100px ${FONT}`;
  return ctx.measureText('W').width / 100 || 0.6;
}

/** The server's columns across the pane's width: the font size follows the width. */
function fitWidth(): void {
  const width = document.documentElement.clientWidth;
  if (!width) return;
  let size = Math.min(MAX_FONT, Math.max(MIN_FONT, Math.floor((width / (term.cols * cellRatio())) * 4) / 4));
  term.options.fontSize = size;
  // Cells are rounded to device pixels: step down until the screen really fits.
  const screen = host.querySelector<HTMLElement>('.xterm-screen');
  for (let i = 0; screen && i < 20 && screen.offsetWidth > width && size > MIN_FONT; i++) {
    size -= 0.25;
    term.options.fontSize = size;
  }
  // Taller than the pane: keep the bottom rows (the prompt) in view.
  host.style.top = `${Math.min(0, document.documentElement.clientHeight - host.offsetHeight)}px`;
}

let shown = '';
let screenTimer: ReturnType<typeof setTimeout> | null = null;

/** The live screen, top to bottom, whatever the user has scrolled to; trailing spaces trimmed. */
function liveRows(): string[] {
  const buf = term.buffer.active;
  const rows: string[] = [];
  for (let i = buf.baseY; i < buf.baseY + term.rows; i++) {
    rows.push(buf.getLine(i)?.translateToString(true) ?? '');
  }
  return rows;
}

function scheduleScreen(): void {
  if (screenTimer !== null) return;
  screenTimer = setTimeout(() => {
    screenTimer = null;
    const lines = liveRows();
    const text = lines.join('\n');
    if (text === shown) return;
    shown = text;
    post({ type: 'screen', lines });
  }, SCREEN_EVERY_MS);
}

window.__teamaiTerminal = (msg: ToPage): void => {
  switch (msg.type) {
    case 'size':
      if (msg.cols > 0 && msg.rows > 0 && (msg.cols !== term.cols || msg.rows !== term.rows)) {
        term.resize(msg.cols, msg.rows);
        fitWidth();
      }
      break;
    case 'data':
      term.write(decode(msg.data), scheduleScreen);
      break;
    case 'reset':
      term.reset();
      scheduleScreen();
      break;
  }
};

window.addEventListener('resize', fitWidth);
fitWidth();
post({ type: 'ready' });
