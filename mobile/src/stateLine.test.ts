import { stateLine } from './stateLine';

const at = { state: 'busy', waiting: false, menu: false, changedAt: 100_000, now: 101_000 };

test.each([
  [at, 'Working…'],
  [{ ...at, menu: true }, 'Waiting for you'],
  [{ ...at, now: 109_999 }, 'Working…'],
  [{ ...at, now: 110_000 }, 'May be waiting for you'],
  [{ ...at, state: 'starting' }, 'Working…'],
  [{ ...at, state: 'starting', now: 110_000 }, 'May be waiting for you'],
  [{ ...at, state: 'idle', now: 999_000 }, null],
  [{ ...at, changedAt: 0, now: 999_000 }, 'Working…'],
  [{ ...at, state: 'disconnected' }, null],
  [{ ...at, state: 'stopped' }, null],
  [{ ...at, waiting: true }, 'Waiting for you'],
  [{ ...at, state: 'starting', waiting: true, now: 999_000 }, 'Waiting for you'],
  [{ ...at, state: 'idle', waiting: true }, 'Waiting for you'],
  [{ ...at, state: 'idle', menu: true }, 'Waiting for you'],
  [{ ...at, state: 'disconnected', waiting: true, menu: true }, null],
  [{ ...at, state: 'stopped', waiting: true, menu: true }, null],
])('%o', (a, want) => expect(stateLine(a)).toBe(want));
