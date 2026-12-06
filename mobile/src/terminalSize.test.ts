import { validSize } from './terminalSize';

it('accepts whole numbers from 1 to 1000', () => {
  expect(validSize(1, 1)).toBe(true);
  expect(validSize(120, 40)).toBe(true);
  expect(validSize(1000, 1000)).toBe(true);
});

it.each([
  [0, 24],
  [80, 0],
  [1001, 24],
  [80, 1001],
  [-1, 24],
  [80.5, 24],
  [80, Number.NaN],
  [Number.POSITIVE_INFINITY, 24],
  ['80', 24],
  [null, 24],
])('refuses %p x %p', (cols, rows) => {
  expect(validSize(cols as unknown, rows as unknown)).toBe(false);
});
