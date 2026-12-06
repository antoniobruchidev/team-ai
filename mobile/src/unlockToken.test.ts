import { getUnlock, setUnlock } from './unlockToken';

it('holds an unlock in memory and drops it', () => {
  expect(getUnlock()).toBeNull();
  setUnlock('u1');
  expect(getUnlock()).toBe('u1');
  setUnlock(null);
  expect(getUnlock()).toBeNull();
});
