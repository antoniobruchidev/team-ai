import { isBlobRef, mediaList } from './waitMedia';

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
