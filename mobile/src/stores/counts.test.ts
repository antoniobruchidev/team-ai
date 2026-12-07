import * as SecureStore from 'expo-secure-store';
import { api } from '@/api';
import { reportFailure } from '@/authSignal';
import { COUNTS_POLL_MS, badgeText, followCounts, loadCounts, markFilesSeen, reloadWorkflows, useCounts } from './counts';
import { useReach } from '@/reach';
import { useWorkflows } from './workflows';

jest.mock('@/api', () => ({ ...jest.requireActual('@/api'), api: jest.fn() }));
jest.mock('@/authSignal', () => ({ reportFailure: jest.fn() }));
const flush = async () => {
  for (let i = 0; i < 10; i++) await Promise.resolve();
};
jest.mock('expo-secure-store', () => {
  const store = new Map<string, string>();
  return {
    getItemAsync: jest.fn(async (k: string) => store.get(k) ?? null),
    setItemAsync: jest.fn(async (k: string, v: string) => void store.set(k, v)),
    deleteItemAsync: jest.fn(async (k: string) => void store.delete(k)),
  };
});

const mockApi = api as jest.Mock;
type Answers = { workflows?: unknown[]; proposals?: unknown[]; tickets?: unknown[]; files?: Record<string, unknown[]>; shell?: Record<string, unknown[]> };
let answers: Answers;

function route(path: string): unknown {
  if (path.startsWith('/api/proposals')) return answers.proposals ?? [];
  if (path === '/api/tickets') return answers.tickets ?? [];
  if (path === '/api/workflows') return answers.workflows ?? [];
  let m = /^\/api\/workflows\/([^/]+)\/files$/.exec(path);
  if (m) return answers.files?.[m[1]] ?? [];
  m = /^\/api\/workflows\/([^/]+)\/shell$/.exec(path);
  if (m) return answers.shell?.[m[1]] ?? [];
  throw new Error(`unexpected ${path}`);
}

beforeEach(async () => {
  answers = {};
  useReach.setState({ unreachable: false });
  mockApi.mockReset();
  (reportFailure as jest.Mock).mockClear();
  mockApi.mockImplementation(async (path: string) => route(path));
  await SecureStore.deleteItemAsync('teamai.filesSeen');
  useCounts.setState({ proposals: 0, tickets: 0, filesNew: false, seen: null, newest: {} });
  useWorkflows.setState({ list: [{ slug: 'a', name: 'A' } as never, { slug: 'b', name: 'B' } as never], slug: 'a' });
});

it('counts pending proposals and open tickets only', async () => {
  answers.proposals = [{ status: 'pending' }, { status: 'approved' }, { status: 'pending' }, { status: 'failed' }];
  answers.tickets = [{ status: 'open' }, { status: 'sent' }, { status: 'open' }, { status: 'open' }, { status: 'returned' }];
  await loadCounts();
  expect(useCounts.getState()).toMatchObject({ proposals: 2, tickets: 3 });
});

it('a new file or command id sets filesNew; markFilesSeen clears it until another arrives', async () => {
  answers.files = { a: [{ id: 'f1', handed_at: 10 }] };
  await loadCounts();
  expect(useCounts.getState().filesNew).toBe(true);
  await markFilesSeen();
  expect(useCounts.getState().filesNew).toBe(false);
  await loadCounts();
  expect(useCounts.getState().filesNew).toBe(false);
  answers.shell = { super: [{ id: 'c1', created_at: 5 }] };
  await loadCounts();
  expect(useCounts.getState().filesNew).toBe(true);
  await markFilesSeen();
  answers.files = { a: [{ id: 'f1', handed_at: 10 }, { id: 'f2', handed_at: 20 }] };
  await loadCounts();
  expect(useCounts.getState().filesNew).toBe(true);
});

it('a command under an unchosen workflow does not light the dot', async () => {
  answers.shell = { b: [{ id: 'c1', created_at: 5 }] };
  answers.files = { b: [{ id: 'f1', handed_at: 5 }] };
  await loadCounts();
  expect(useCounts.getState().filesNew).toBe(false);
});

it('asks only about the chosen workflow and super: two files lists and two shell lists', async () => {
  await loadCounts();
  const paths = mockApi.mock.calls.map((c) => c[0]).sort();
  expect(paths).toEqual([
    '/api/proposals?status=pending',
    '/api/tickets',
    '/api/workflows/a/files',
    '/api/workflows/a/shell',
    '/api/workflows/super/files',
    '/api/workflows/super/shell',
  ]);
});

it('switching workflow shows what is unseen there and not what was seen there', async () => {
  answers.files = { a: [{ id: 'f1', handed_at: 10 }], b: [{ id: 'g1', handed_at: 7 }] };
  await loadCounts();
  await markFilesSeen(); // a's file seen
  expect(useCounts.getState().filesNew).toBe(false);
  useWorkflows.setState({ slug: 'b' });
  await loadCounts();
  expect(useCounts.getState().filesNew).toBe(true); // b's is unseen
  await markFilesSeen();
  useWorkflows.setState({ slug: 'a' });
  await loadCounts();
  expect(useCounts.getState().filesNew).toBe(false);
});

it('following reloads when the chosen workflow changes', async () => {
  answers.files = { b: [{ id: 'g1', handed_at: 7 }] };
  const stop = followCounts();
  await flush();
  expect(useCounts.getState().filesNew).toBe(false);
  useWorkflows.setState({ slug: 'b' });
  await flush();
  expect(useCounts.getState().filesNew).toBe(true);
  stop();
});

it('drops a slow older answer that arrives after a newer one', async () => {
  let slow!: (v: unknown) => void;
  mockApi.mockImplementationOnce(() => new Promise((r) => (slow = r))); // proposals of the first load
  const first = loadCounts();
  answers.proposals = [{ status: 'pending' }];
  await loadCounts();
  expect(useCounts.getState().proposals).toBe(1);
  slow([]);
  await first;
  expect(useCounts.getState().proposals).toBe(1);
});

it('skips a timer tick while the previous load is in flight', async () => {
  jest.useFakeTimers();
  let release!: (v: unknown) => void;
  mockApi.mockImplementation((path: string) =>
    path === '/api/tickets' ? new Promise((r) => (release = r)) : Promise.resolve(route(path)),
  );
  const stop = followCounts();
  await flush();
  const calls = mockApi.mock.calls.length;
  jest.advanceTimersByTime(COUNTS_POLL_MS * 2);
  await flush();
  expect(mockApi.mock.calls.length).toBe(calls);
  release([]);
  await flush();
  jest.advanceTimersByTime(COUNTS_POLL_MS);
  await flush();
  expect(mockApi.mock.calls.length).toBeGreaterThan(calls);
  stop();
  jest.useRealTimers();
});

it('treats a non-array answer as an empty list', async () => {
  mockApi.mockImplementation(async (path: string) => (path === '/api/tickets' ? { oops: true } : route(path)));
  await expect(loadCounts()).resolves.toBeUndefined();
  expect(useCounts.getState().tickets).toBe(0);
});

it('reports a gate failure to the app', async () => {
  const { ApiError } = jest.requireActual('@/api') as typeof import('@/api');
  mockApi.mockImplementation(async () => {
    throw new ApiError(401, null, 'x');
  });
  await loadCounts();
  expect(reportFailure).toHaveBeenCalled();
});

it('remembers what was seen across launches', async () => {
  answers.files = { a: [{ id: 'f1', handed_at: 10 }] };
  await loadCounts();
  await markFilesSeen();
  useCounts.setState({ filesNew: false, seen: null, newest: {} });
  await loadCounts();
  expect(useCounts.getState().filesNew).toBe(false);
});

it('one failing request does not blank the other counts', async () => {
  answers.tickets = [{ status: 'open' }];
  mockApi.mockImplementation(async (path: string) => {
    if (path.startsWith('/api/proposals')) throw new Error('down');
    return route(path);
  });
  await loadCounts();
  expect(useCounts.getState().tickets).toBe(1);
});

it('badgeText shows nothing at 0 and 9+ above 9', () => {
  expect(badgeText(0)).toBe('');
  expect(badgeText(1)).toBe('1');
  expect(badgeText(9)).toBe('9');
  expect(badgeText(10)).toBe('9+');
});

describe('reloadWorkflows', () => {
  it('reloads while the list is empty', () => {
    expect(reloadWorkflows({ empty: true, wasUnreachable: false, unreachable: false })).toBe(true);
    expect(reloadWorkflows({ empty: true, wasUnreachable: true, unreachable: true })).toBe(true);
  });
  it('reloads right after TeamAI can be reached again', () => {
    expect(reloadWorkflows({ empty: false, wasUnreachable: true, unreachable: false })).toBe(true);
  });
  it('leaves a list alone otherwise', () => {
    expect(reloadWorkflows({ empty: false, wasUnreachable: false, unreachable: false })).toBe(false);
    expect(reloadWorkflows({ empty: false, wasUnreachable: true, unreachable: true })).toBe(false);
    expect(reloadWorkflows({ empty: false, wasUnreachable: false, unreachable: true })).toBe(false);
  });
});

it('a look at the counts loads the workflows while none are listed (a launch without network)', async () => {
  useWorkflows.setState({ list: [], slug: null });
  answers.workflows = [{ slug: 'a', name: 'A' }];
  await loadCounts();
  await flush();
  expect(mockApi).toHaveBeenCalledWith('/api/workflows');
  expect(useWorkflows.getState().slug).toBe('a');
});

it('a look at the counts reloads the workflows once TeamAI answers again, and only then', async () => {
  useReach.setState({ unreachable: true });
  answers.workflows = [{ slug: 'a', name: 'A' }, { slug: 'b', name: 'B' }];
  mockApi.mockImplementation(async (path: string) => {
    useReach.setState({ unreachable: false }); // the answer itself clears it
    return route(path);
  });
  await loadCounts();
  await flush();
  expect(mockApi).toHaveBeenCalledWith('/api/workflows');
  mockApi.mockClear();
  await loadCounts();
  expect(mockApi).not.toHaveBeenCalledWith('/api/workflows');
});
