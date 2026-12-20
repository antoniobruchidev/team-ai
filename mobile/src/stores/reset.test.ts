import * as SecureStore from 'expo-secure-store';
import { resetStores } from './reset';
import { useCounts, followCounts } from './counts';
import { followOperator, useOperatorStatus } from './operator';
import { followSuperStatus, useSuperStatus } from './superStatus';
import { useUi } from './ui';
import { useWorkflows } from './workflows';
import { startWaitsPolling, useWaits } from './waits';
import { api } from '@/api';
import { setUnlock, getUnlock } from '@/unlockToken';
import { ensureUnlock, useUnlock } from '@/unlock';
import { useReach } from '@/reach';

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
  const unsubs = [followSuperStatus(), followCounts(), followOperator('a'), startWaitsPolling()];
  await SecureStore.setItemAsync('teamai.workflow', 'a');
  await SecureStore.setItemAsync('teamai.filesSeen', '{}');
  useWorkflows.setState({ list: [{ slug: 'a' } as never], slug: 'a' });
  useCounts.setState({ proposals: 3, tickets: 2, filesNew: true, seen: { 'a:files': 1 }, newest: { 'a:files': 2 } });
  useSuperStatus.setState({ running: true, state: 'starting', waiting: true, dogs: true, loaded: true });
  useUi.setState({ superOpen: true });
  useWaits.setState({ slug: 'a', waits: [{ run_id: 'r', node_id: 'n' } as never], aside: true, draft: 'x' });

  await resetStores();

  expect(useWorkflows.getState()).toMatchObject({ list: [], slug: null });
  expect(useCounts.getState()).toMatchObject({ proposals: 0, tickets: 0, filesNew: false, seen: null, newest: {} });
  expect(useSuperStatus.getState()).toMatchObject({ running: false, state: 'stopped', waiting: false, dogs: false, loaded: false });
  expect(useOperatorStatus.getState()).toMatchObject({ slug: null, running: false });
  expect(useUi.getState().superOpen).toBe(false);
  expect(useWaits.getState()).toMatchObject({ slug: null, waits: [], aside: false, draft: '' });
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
  for (let i = 0; i < 5; i++) await Promise.resolve(); // its first look answers
  mockApi.mockClear();
  jest.advanceTimersByTime(5000);
  expect(mockApi).toHaveBeenCalled();
  fresh();
});

it('an answer that comes back after sign-out is dropped: the workflows stay empty', async () => {
  let answer!: (v: unknown) => void;
  mockApi.mockImplementationOnce(() => new Promise((r) => (answer = r)));
  const loading = useWorkflows.getState().load();
  await resetStores();
  answer([{ slug: 'old' }]);
  await loading;
  expect(useWorkflows.getState()).toMatchObject({ list: [], slug: null });
});

it("an action's answer that comes back after sign-out is dropped: Super stays at its start", async () => {
  let answer!: (v: unknown) => void;
  mockApi.mockImplementationOnce(() => new Promise((r) => (answer = r)));
  const stopping = useSuperStatus.getState().stop();
  await resetStores();
  answer({ state: 'busy', dogs: true });
  await stopping;
  expect(useSuperStatus.getState()).toMatchObject({ running: false, dogs: false, loaded: false, error: null });
});

it('a failure that comes back after sign-out leaves no error behind', async () => {
  let fail!: (e: unknown) => void;
  mockApi.mockImplementationOnce(() => new Promise((_r, j) => (fail = j)));
  const stopping = useSuperStatus.getState().stop();
  await resetStores();
  fail(new Error('down'));
  await stopping;
  expect(useSuperStatus.getState().error).toBeNull();
});

it('sign-out forgets that TeamAI could not be reached', async () => {
  useReach.setState({ unreachable: true });
  await resetStores();
  expect(useReach.getState().unreachable).toBe(false);
});
