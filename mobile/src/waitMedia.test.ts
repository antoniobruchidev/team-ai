import { withPolicy } from './handed';
import { isBlobRef, mediaList, PAGE_CSP } from './waitMedia';

const B = 'https://example.com';

test('a storage clip becomes an image with the file URL', () => {
  const m = mediaList(B, 'wf', { storage: 's1', path: 'shots/a.png' });
  expect(m).toHaveLength(1);
  expect(m[0].kind).toBe('image');
  expect(m[0].url.endsWith('/api/workflows/wf/storage/s1/files/shots/a.png')).toBe(true);
});

test('a space is encoded', () => {
  expect(mediaList(B, 'wf', { storage: 's1', path: 'a b.png' })[0].url).toContain('/files/a%20b.png');
});

test.each([
  [{ storage: 's1', path: '../a.png' }],
  [{ storage: 's1', path: '/a.png' }],
  [{ storage: 's1', path: 'a\\b.png' }],
  [{ storage: 's1', path: 'https://example.com/a.png' }],
  [{ storage: 's1', path: 'a.exe' }],
  [{ storage: 's/1', path: 'a.png' }],
  [{ storage: 's1', path: 'a//b.png' }],
  [{ storage: 's1', path: './a.png' }],
])('refuses %j', (clip) => {
  expect(mediaList(B, 'wf', clip)).toEqual([]);
});

test('a list keeps its order and kinds', () => {
  const m = mediaList(B, 'wf', [
    { storage: 's1', path: 'b.mp3' },
    { storage: 's1', path: 'a.mp4' },
  ]);
  expect(m.map((x) => x.kind)).toEqual(['audio', 'video']);
});

test('isBlobRef', () => {
  expect(isBlobRef({ $blob: 'x' })).toBe(true);
  expect(isBlobRef({ $blob: 1 })).toBe(false);
  expect(isBlobRef('x')).toBe(false);
  expect(isBlobRef(null)).toBe(false);
});

describe('the page document', () => {
  test('policy: inline script and style, data media, no forms or base', () => {
    expect(PAGE_CSP).toContain("default-src 'none'");
    expect(PAGE_CSP).toContain("script-src 'unsafe-inline'");
    expect(PAGE_CSP).toContain("media-src data:");
    expect(PAGE_CSP).toContain("form-action 'none'");
    expect(PAGE_CSP).toContain("base-uri 'none'");
    expect(PAGE_CSP).not.toMatch(/https?:/);
  });
  test('doctype and policy first, hostile tags stripped, scripts kept', () => {
    const doc: string = withPolicy(
      '<!DOCTYPE html><link rel="preconnect" href="https://x"><meta http-equiv="refresh" content="0;url=https://x"><base href="https://x"><iframe src="https://x"></iframe><object data="x"></object><embed src="x"><script>1</script><p>hi</p>',
      PAGE_CSP,
    );
    expect(doc.startsWith('<!doctype html><meta http-equiv="Content-Security-Policy"')).toBe(true);
    expect(doc).toContain(PAGE_CSP);
    for (const t of ['<link', '<base', '<iframe', '<object', '<embed']) expect(doc).not.toContain(t);
    expect(doc.match(/<meta/g)).toHaveLength(4);
    expect(doc).not.toContain('refresh');
    expect(doc).toContain('<script>1</script><p>hi</p>');
  });
});
