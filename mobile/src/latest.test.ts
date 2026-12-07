import { latest } from './latest';

it('only the newest probe is current', () => {
  const probe = latest();
  const first = probe();
  expect(first()).toBe(true);
  const second = probe();
  expect(first()).toBe(false);
  expect(second()).toBe(true);
});
