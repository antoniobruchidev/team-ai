import { createHash } from 'crypto';
import { readFileSync } from 'fs';
import { join } from 'path';
import { TERMINAL_HTML, TERMINAL_SOURCE_HASH } from './terminalHtml';

const ROOT = join(__dirname, '..');
// Same files, same order as scripts/build-terminal-html.mjs.
const SOURCES = ['terminal-web/terminal.ts', 'src/theme.ts'];

it('is generated from the current page sources (else run npm run build:terminal)', () => {
  const hash = createHash('sha256');
  for (const f of SOURCES) hash.update(readFileSync(join(ROOT, f)));
  expect(TERMINAL_SOURCE_HASH).toBe(hash.digest('hex'));
});

it('allows no network and no outside script or style', () => {
  expect(TERMINAL_HTML).toContain(
    `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">`,
  );
  expect(TERMINAL_HTML).not.toMatch(/<script[^>]+src=/i);
  expect(TERMINAL_HTML).not.toMatch(/<link[^>]+href=/i);
});
