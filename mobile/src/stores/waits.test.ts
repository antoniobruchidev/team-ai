import { api, ApiError } from '@/api';
import type { Wait } from '@/waits';
import { waitKey } from '@/waits';
import { current, useWaits } from './waits';
import { useWorkflows } from './workflows';

jest.mock('@/api', () => ({ ...jest.requireActual('@/api'), api: jest.fn() }));
jest.mock('@/authSignal', () => ({ reportFailure: jest.fn() }));

const mockApi = api as jest.Mock;

const wait = (over: Partial<Wait> = {}): Wait => ({
  run_id: 'r1',
  node_id: 'n1',
  iteration: null,
  since: 1,
  name: 'Ask',
  type: 'human_input',
  prompt: 'What now?',
  schema: { type: 'string' },
  display: null,
  ...over,
});

let served: Wait[];

/** Answers the wait the card shows now, as the card does. */
const answerShown = (value: unknown) => {
  const w = current(useWaits.getState());
  return useWaits.getState().answer(value, w ? waitKey(w) : '');
};

beforeEach(() => {
  served = [];
  mockApi.mockReset();
  mockApi.mockImplementation(async (path: string) => {
    if (path.endsWith('/waits')) return { waits: served };
    return {};
  });
  useWaits.getState().reset();
  useWorkflows.setState({ list: [{ slug: 'a' } as never, { slug: 'b' } as never], slug: 'a' });
});

// Clears the notice timer an answer may have left.
afterEach(() => useWaits.getState().reset());

it('test poll orders oldest first and skips null kinds', async () => {
  served = [
    wait({ node_id: 'late', since: 30 }),
    wait({ node_id: 'odd', since: 5, schema: { type: 'number' } }),
    wait({ node_id: 'early', since: 10 }),
  ];
  await useWaits.getState().poll();
  expect(mockApi).toHaveBeenCalledWith('/api/workflows/a/waits');
  const s = useWaits.getState();
  expect(s.slug).toBe('a');
  expect(s.waits.map((w) => w.node_id)).toEqual(['early', 'late']);
  expect(current(s)?.node_id).toBe('early');
});

it('test a new wait clears aside', async () => {
  served = [wait()];
  await useWaits.getState().poll();
  useWaits.getState().setAside(true);
  served = [wait(), wait({ node_id: 'n2', since: 2 })];
  await useWaits.getState().poll();
  expect(useWaits.getState().aside).toBe(false);
});

it('test the same wait does not clear aside', async () => {
  served = [wait()];
  await useWaits.getState().poll();
  useWaits.getState().setAside(true);
  await useWaits.getState().poll();
  expect(useWaits.getState().aside).toBe(true);
  useWaits.getState().reveal();
  expect(useWaits.getState().aside).toBe(false);
});

it('test answer posts node_id and value to the run\'s input route', async () => {
  served = [wait({ run_id: 'run 1' })];
  await useWaits.getState().poll();
  useWaits.getState().setDraft('hello');
  await answerShown('hello');
  expect(mockApi).toHaveBeenLastCalledWith('/api/runs/run%201/input', { method: 'POST', json: { node_id: 'n1', value: 'hello' } });
  const s = useWaits.getState();
  expect(s.waits).toEqual([]);
  expect(s.sending).toBe(false);
  expect(s.draft).toBe('');
});

it('test answer carries the wait\'s iteration', async () => {
  served = [wait({ iteration: 2 })];
  await useWaits.getState().poll();
  await answerShown('x');
  expect(mockApi).toHaveBeenLastCalledWith('/api/runs/r1/input', {
    method: 'POST',
    json: { node_id: 'n1', value: 'x', iteration: 2 },
  });
});

it('test answer while sending posts once', async () => {
  served = [wait()];
  await useWaits.getState().poll();
  mockApi.mockClear();
  const one = answerShown(true);
  const two = answerShown(true);
  await Promise.all([one, two]);
  expect(mockApi).toHaveBeenCalledTimes(1);
});

it('test 409 drops the wait and sets Already answered', async () => {
  served = [wait(), wait({ node_id: 'n2', since: 2 })];
  await useWaits.getState().poll();
  mockApi.mockRejectedValueOnce(new ApiError(409, null, 'not waiting'));
  await answerShown('x');
  const s = useWaits.getState();
  expect(s.notice).toBe('Already answered');
  expect(s.waits.map((w) => w.node_id)).toEqual(['n2']);
});

it('the notice clears after 3 s', async () => {
  jest.useFakeTimers();
  try {
    served = [wait()];
    await useWaits.getState().poll();
    mockApi.mockRejectedValueOnce(new ApiError(404, null, 'gone'));
    await answerShown('x');
    expect(useWaits.getState().notice).toBe('Already answered');
    jest.advanceTimersByTime(2_999);
    expect(useWaits.getState().notice).toBe('Already answered');
    jest.advanceTimersByTime(1);
    expect(useWaits.getState().notice).toBeNull();
  } finally {
    jest.useRealTimers();
  }
});

it('a failure other than gone keeps the wait and shows the error', async () => {
  served = [wait()];
  await useWaits.getState().poll();
  mockApi.mockRejectedValueOnce(new ApiError(500, null, 'boom'));
  await answerShown('x');
  const s = useWaits.getState();
  expect(s.waits).toHaveLength(1);
  expect(s.error).toBe('boom');
  expect(s.sending).toBe(false);
});

it('test a poll answer for the previous slug is dropped', async () => {
  let release: (v: unknown) => void = () => undefined;
  mockApi.mockImplementationOnce(() => new Promise((r) => (release = r)));
  const look = useWaits.getState().poll();
  useWorkflows.setState({ slug: 'b' });
  release({ waits: [wait()] });
  await look;
  expect(useWaits.getState().waits).toEqual([]);
});

it('test the same node at the next iteration shows again after it was answered', async () => {
  served = [wait({ iteration: 1 })];
  await useWaits.getState().poll();
  await answerShown('first');
  expect(useWaits.getState().waits).toEqual([]);
  // The server has not dropped it yet: it stays hidden.
  await useWaits.getState().poll();
  expect(useWaits.getState().waits).toEqual([]);
  useWaits.getState().setAside(true);
  served = [wait({ iteration: 2, since: 5 })];
  await useWaits.getState().poll();
  const s = useWaits.getState();
  expect(current(s)?.iteration).toBe(2);
  expect(s.aside).toBe(false);
});

it('the draft resets when the current wait changes', async () => {
  served = [wait()];
  await useWaits.getState().poll();
  useWaits.getState().setDraft('typed');
  useWaits.getState().appendDraft('more');
  expect(useWaits.getState().draft).toBe('typed more');
  await useWaits.getState().poll();
  expect(useWaits.getState().draft).toBe('typed more');
  served = [wait({ node_id: 'n0', since: 0 }), wait()];
  await useWaits.getState().poll();
  expect(useWaits.getState().draft).toBe('');
});

it('test an answer for a wait no longer shown posts nothing', async () => {
  served = [wait({ node_id: 'a' })];
  await useWaits.getState().poll();
  const shownKey = waitKey(current(useWaits.getState())!);
  // A was answered on the desktop; B takes its place before the tap lands.
  served = [wait({ node_id: 'b', since: 2 })];
  await useWaits.getState().poll();
  mockApi.mockClear();
  await useWaits.getState().answer('for a', shownKey);
  expect(mockApi).not.toHaveBeenCalled();
  expect(current(useWaits.getState())?.node_id).toBe('b');
  expect(useWaits.getState().sending).toBe(false);
});
