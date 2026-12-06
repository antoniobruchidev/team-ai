import * as SecureStore from 'expo-secure-store';
import { resetStores } from './reset';
import { useCounts, followCounts } from './counts';
import { followOperator, useOperatorStatus } from './operator';
import { followSuperStatus, useSuperStatus } from './superStatus';
import { useUi } from './ui';
import { useWorkflows } from './workflows';
import { api } from '@/api';
import { setUnlock, getUnlock } from '@/unlockToken';
import { ensureUnlock, useUnlock } from '@/unlock';

jest.mock('@/api', () => ({ ...jest.requireActual('@/api'), api: jest.fn() }));
jest.mock('expo-secure-store', () => {
  const store = new Map<string, string>();
  return {
    getItemAsync: jest.fn(async (k: string) => store.get(k) ?? null),
    setItemAsync: jest.fn(async (k: string, v: string) => void store.set(k, v)),
    deleteItemAsync: jest.fn(async (k: string) => void store.delete(k)),
  };
});
const mockApi = api as jest.Mock;

beforeEach(() => {
  jest.useFakeTimers();
  mockApi.mockReset();
  mockApi.mockResolvedValue([]);
});
afterEach(() => jest.useRealTimers());

it('stops every poller, empties every store and forgets the remembered keys', async () => {
  const unsubs = [followSuperStatus(), followCounts(), followOperator('a')];
  await SecureStore.setItemAsync('teamai.workflow', 'a');
  await SecureStore.setItemAsync('teamai.filesSeen', '{}');
  useWorkflows.setState({ list: [{ slug: 'a' } as never], slug: 'a' });
  useCounts.setState({ proposals: 3, tickets: 2, filesNew: true, seen: { 'a:files': 1 }, newest: { 'a:files': 2 } });
  useSuperStatus.setState({ running: true, dogs: true, loaded: true });
  useUi.setState({ superOpen: true });

  await resetStores();

  expect(useWorkflows.getState()).toMatchObject({ list: [], slug: null });
  expect(useCounts.getState()).toMatchObject({ proposals: 0, tickets: 0, filesNew: false, seen: null, newest: {} });
  expect(useSuperStatus.getState()).toMatchObject({ running: false, dogs: false, loaded: false });
  expect(useOperatorStatus.getState()).toMatchObject({ slug: null, running: false });
  expect(useUi.getState().superOpen).toBe(false);
  expect(await SecureStore.getItemAsync('teamai.workflow')).toBeNull();
  expect(await SecureStore.getItemAsync('teamai.filesSeen')).toBeNull();

  mockApi.mockClear();
  jest.advanceTimersByTime(60_000);
  expect(mockApi).not.toHaveBeenCalled();
  unsubs.forEach((u) => u()); // late unsubscribes must be harmless
  jest.advanceTimersByTime(60_000);
  expect(mockApi).not.toHaveBeenCalled();
});

it('sign-out drops the shell unlock and closes a waiting sheet', async () => {
  setUnlock('t1');
  expect(useUnlock.getState().held).toBe(true);
  await resetStores();
  expect(getUnlock()).toBeNull();
  expect(useUnlock.getState().held).toBe(false);
  const waiting = ensureUnlock();
  await resetStores();
  await expect(waiting).resolves.toBe(false);
  expect(useUnlock.getState().prompting).toBe(false);
});

it('followers that start after a reset still poll and stop cleanly', async () => {
  const old = followSuperStatus();
  await resetStores();
  const fresh = followSuperStatus();
  old(); // must not stop the new follower
  mockApi.mockClear();
  jest.advanceTimersByTime(5000);
  expect(mockApi).toHaveBeenCalled();
  fresh();
});
