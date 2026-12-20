import { createHash } from 'crypto';
import { readFileSync } from 'fs';
import { join } from 'path';
import { TERMINAL_HTML, TERMINAL_SOURCE_HASH } from './terminalHtml';

const ROOT = join(__dirname, '..');
// Same inputs, same order as scripts/build-terminal-html.mjs.
const SOURCES = ['scripts/build-terminal-html.mjs', 'terminal-web/terminal.ts', 'src/theme.ts', 'src/terminalSize.ts', 'src/terminalRows.ts'];

it('is generated from the current page sources and xterm (else run npm run build:terminal)', () => {
  const hash = createHash('sha256');
  for (const f of SOURCES) hash.update(readFileSync(join(ROOT, f)));
  const xterm = JSON.parse(readFileSync(join(ROOT, 'node_modules/@xterm/xterm/package.json'), 'utf8'));
  hash.update(`@xterm/xterm@${xterm.version}`);
  expect(TERMINAL_SOURCE_HASH).toBe(hash.digest('hex'));
});

it('allows no network and no outside script or style', () => {
  expect(TERMINAL_HTML).toContain(
    `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">`,
  );
  expect(TERMINAL_HTML).not.toMatch(/<script[^>]+src=/i);
  expect(TERMINAL_HTML).not.toMatch(/<link[^>]+href=/i);
});
