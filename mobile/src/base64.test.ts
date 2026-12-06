import { fromBase64, toBase64 } from './base64';

it('matches the standard encoding, padding included', () => {
  const ascii = (s: string) => Uint8Array.from(s, (c) => c.charCodeAt(0));
  expect(toBase64(ascii(''))).toBe('');
  expect(toBase64(ascii('f'))).toBe('Zg==');
  expect(toBase64(ascii('fo'))).toBe('Zm8=');
  expect(toBase64(ascii('foo'))).toBe('Zm9v');
  expect(toBase64(ascii('foobar'))).toBe('Zm9vYmFy');
  expect(toBase64(Uint8Array.of(0xff, 0xfe, 0x00))).toBe('//4A');
});

it('round trips every byte value', () => {
  const all = Uint8Array.from({ length: 256 }, (_, i) => i);
  expect(fromBase64(toBase64(all))).toEqual(all);
  expect(toBase64(all)).toBe(Buffer.from(all).toString('base64'));
});

it('round trips arbitrary bytes of every length remainder', () => {
  let seed = 7;
  const rand = () => (seed = (seed * 1103515245 + 12345) % 2 ** 31) & 0xff;
  for (let len = 0; len < 200; len++) {
    const bytes = Uint8Array.from({ length: len }, rand);
    expect(fromBase64(toBase64(bytes))).toEqual(bytes);
  }
});
