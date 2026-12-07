import { monoFont } from './mono';

test('the monospace font is Menlo on iPhone and the system monospace on Android', () => {
  expect(monoFont('ios')).toBe('Menlo');
  expect(monoFont('android')).toBe('monospace');
});
