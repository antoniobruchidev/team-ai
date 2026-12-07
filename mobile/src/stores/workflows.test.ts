import * as SecureStore from 'expo-secure-store';
import { api } from '@/api';
import { useWorkflows } from './workflows';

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
const wf = (slug: string) => ({ slug, name: slug.toUpperCase() });

beforeEach(async () => {
  mockApi.mockReset();
  await SecureStore.deleteItemAsync('teamai.workflow');
  useWorkflows.setState({ list: [], slug: null });
});

it('picks the first workflow when nothing is remembered', async () => {
  mockApi.mockResolvedValue([wf('a'), wf('b')]);
  await useWorkflows.getState().load();
  expect(useWorkflows.getState()).toMatchObject({ slug: 'a' });
  expect(useWorkflows.getState().list).toHaveLength(2);
});

it('remembers the pick across launches', async () => {
  mockApi.mockResolvedValue([wf('a'), wf('b')]);
  await useWorkflows.getState().load();
  await useWorkflows.getState().pick('b');
  useWorkflows.setState({ list: [], slug: null }); // a new launch
  await useWorkflows.getState().load();
  expect(useWorkflows.getState().slug).toBe('b');
});

it('falls back to the first workflow when the remembered one is gone', async () => {
  await SecureStore.setItemAsync('teamai.workflow', 'gone');
  mockApi.mockResolvedValue([wf('a'), wf('b')]);
  await useWorkflows.getState().load();
  expect(useWorkflows.getState().slug).toBe('a');
});

it('keeps the current pick on a reload while it still exists', async () => {
  mockApi.mockResolvedValue([wf('a'), wf('b')]);
  await useWorkflows.getState().load();
  await useWorkflows.getState().pick('b');
  await useWorkflows.getState().load();
  expect(useWorkflows.getState().slug).toBe('b');
});

it('has no pick when there are no workflows, and keeps the old list when the request fails', async () => {
  mockApi.mockResolvedValueOnce([]);
  await useWorkflows.getState().load();
  expect(useWorkflows.getState().slug).toBeNull();
  mockApi.mockResolvedValueOnce([wf('a')]);
  await useWorkflows.getState().load();
  mockApi.mockRejectedValueOnce(new Error('down'));
  await useWorkflows.getState().load();
  expect(useWorkflows.getState().list).toHaveLength(1);
});

it('ignores a pick that is not in the list', async () => {
  mockApi.mockResolvedValue([wf('a')]);
  await useWorkflows.getState().load();
  await useWorkflows.getState().pick('zzz');
  expect(useWorkflows.getState().slug).toBe('a');
});
