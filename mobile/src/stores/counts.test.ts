import * as SecureStore from 'expo-secure-store';
import { api } from '@/api';
import { badgeText, loadCounts, markFilesSeen, useCounts } from './counts';
import { useWorkflows } from './workflows';

jest.mock('@/api', () => ({ api: jest.fn() }));
jest.mock('expo-secure-store', () => {
  const store = new Map<string, string>();
  return {
    getItemAsync: jest.fn(async (k: string) => store.get(k) ?? null),
    setItemAsync: jest.fn(async (k: string, v: string) => void store.set(k, v)),
    deleteItemAsync: jest.fn(async (k: string) => void store.delete(k)),
  };
});

const mockApi = api as jest.Mock;
type Answers = { proposals?: unknown[]; tickets?: unknown[]; files?: Record<string, unknown[]>; shell?: Record<string, unknown[]> };
let answers: Answers;

function route(path: string): unknown {
  if (path.startsWith('/api/proposals')) return answers.proposals ?? [];
  if (path === '/api/tickets') return answers.tickets ?? [];
  let m = /^\/api\/workflows\/([^/]+)\/files$/.exec(path);
  if (m) return answers.files?.[m[1]] ?? [];
  m = /^\/api\/workflows\/([^/]+)\/shell$/.exec(path);
  if (m) return answers.shell?.[m[1]] ?? [];
  throw new Error(`unexpected ${path}`);
}

beforeEach(async () => {
  answers = {};
  mockApi.mockReset();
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
  answers.shell = { b: [{ id: 'c1', created_at: 5 }] };
  await loadCounts();
  expect(useCounts.getState().filesNew).toBe(true);
  await markFilesSeen();
  answers.files = { a: [{ id: 'f1', handed_at: 10 }, { id: 'f2', handed_at: 20 }] };
  await loadCounts();
  expect(useCounts.getState().filesNew).toBe(true);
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
