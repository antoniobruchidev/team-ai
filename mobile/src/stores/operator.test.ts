import { api, ApiError } from '@/api';
import { followOperator, hasMenusFor, selectLoaded, useOperatorStatus } from './operator';

jest.mock('@/api', () => {
  class ApiError extends Error {
    status: number;
    code: string | null;
    constructor(status: number, code: string | null, message: string) {
      super(message);
      this.status = status;
      this.code = code;
    }
  }
  return { api: jest.fn(), ApiError };
});

const mockApi = api as jest.Mock;
const st = (over: object = {}) => ({ agent: 'claude_code', state: 'idle', has_menus: true, ...over });
const flush = async () => {
  for (let i = 0; i < 5; i++) await Promise.resolve();
};

beforeEach(() => {
  jest.useFakeTimers();
  mockApi.mockReset();
  useOperatorStatus.setState({ slug: null, running: false, agent: null, hasMenus: false, loaded: false, error: null });
});
afterEach(() => jest.useRealTimers());

it('reads running, agent and hasMenus from the status for the followed slug only', async () => {
  mockApi.mockResolvedValue(st({ state: 'busy', agent: 'opencode', has_menus: false }));
  const stop = followOperator('wf');
  await flush();
  expect(mockApi).toHaveBeenCalledWith('/api/workflows/wf/operator');
  expect(useOperatorStatus.getState()).toMatchObject({ running: true, agent: 'opencode', hasMenus: false });
  stop();
});

it('is not running when stopped', async () => {
  mockApi.mockResolvedValue(st({ state: 'stopped' }));
  const stop = followOperator('wf');
  await flush();
  expect(useOperatorStatus.getState().running).toBe(false);
  stop();
});

it('gives the state and whether the agent waits; an older TeamAI does not say so', async () => {
  mockApi.mockResolvedValueOnce(st({ state: 'starting', waiting: true })).mockResolvedValueOnce(st({ state: 'busy' }));
  const stop = followOperator('wf');
  expect(useOperatorStatus.getState()).toMatchObject({ state: 'stopped', waiting: false });
  await flush();
  expect(useOperatorStatus.getState()).toMatchObject({ state: 'starting', waiting: true });
  jest.advanceTimersByTime(5_000);
  await flush();
  expect(useOperatorStatus.getState()).toMatchObject({ state: 'busy', waiting: false });
  stop();
  expect(useOperatorStatus.getState()).toMatchObject({ state: 'stopped', waiting: false });
});

it('derives hasMenus from the agent name when the status lacks the field', () => {
  expect(hasMenusFor({ agent: 'claude_code' })).toBe(true);
  expect(hasMenusFor({ agent: 'codex' })).toBe(false);
  expect(hasMenusFor({ agent: 'opencode' })).toBe(false);
  expect(hasMenusFor({ agent: 'claude_code', has_menus: false })).toBe(false);
});

it('polls every 5 s and stop clears the timer', async () => {
  mockApi.mockResolvedValue(st());
  const stop = followOperator('wf');
  await flush();
  jest.advanceTimersByTime(5000);
  await flush();
  expect(mockApi).toHaveBeenCalledTimes(2);
  stop();
  jest.advanceTimersByTime(20_000);
  await flush();
  expect(mockApi).toHaveBeenCalledTimes(2);
});

it('switching slug resets the state and drops the old slug answer', async () => {
  let slow!: (v: unknown) => void;
  mockApi.mockImplementationOnce(() => new Promise((r) => (slow = r)));
  const stopA = followOperator('a');
  stopA();
  mockApi.mockResolvedValueOnce(st({ state: 'stopped' }));
  const stopB = followOperator('b');
  await flush();
  slow(st({ state: 'busy' }));
  await flush();
  expect(useOperatorStatus.getState()).toMatchObject({ slug: 'b', running: false });
  stopB();
});

it('start and stop post to the routes and take the answer', async () => {
  mockApi.mockResolvedValue(st({ state: 'stopped' }));
  const stop = followOperator('wf');
  await flush();
  mockApi.mockResolvedValue(st({ state: 'starting' }));
  await useOperatorStatus.getState().start();
  expect(mockApi).toHaveBeenCalledWith('/api/workflows/wf/operator/start', { method: 'POST' });
  expect(useOperatorStatus.getState().running).toBe(true);
  mockApi.mockResolvedValue(st({ state: 'stopped' }));
  await useOperatorStatus.getState().stop();
  expect(mockApi).toHaveBeenCalledWith('/api/workflows/wf/operator/stop', { method: 'POST' });
  expect(useOperatorStatus.getState().running).toBe(false);
  stop();
});

it('keeps an action failure as the error', async () => {
  mockApi.mockResolvedValue(st({ state: 'stopped' }));
  const stop = followOperator('wf');
  await flush();
  mockApi.mockRejectedValueOnce(new ApiError(409, null, 'no OS user'));
  await useOperatorStatus.getState().start();
  expect(useOperatorStatus.getState().error).toBe('no OS user');
  stop();
});

it('is loaded only after the first answer for the followed slug', async () => {
  mockApi.mockResolvedValue(st({ state: 'stopped' }));
  const stop = followOperator('wf');
  expect(useOperatorStatus.getState().loaded).toBe(false);
  await flush();
  expect(useOperatorStatus.getState().loaded).toBe(true);
  stop();
  expect(useOperatorStatus.getState().loaded).toBe(false);
});

it('useOperator reports loaded false for another slug', () => {
  useOperatorStatus.setState({ slug: 'a', loaded: true });
  expect(selectLoaded('b')).toBe(false);
  expect(selectLoaded('a')).toBe(true);
});

it('skips a tick while the last look is still in flight', async () => {
  let answer!: (v: unknown) => void;
  mockApi.mockImplementationOnce(() => new Promise((r) => (answer = r)));
  const stop = followOperator('wf');
  jest.advanceTimersByTime(5000);
  jest.advanceTimersByTime(5000);
  await flush();
  expect(mockApi).toHaveBeenCalledTimes(1);
  mockApi.mockResolvedValue(st());
  answer(st());
  await flush();
  jest.advanceTimersByTime(5000);
  await flush();
  expect(mockApi).toHaveBeenCalledTimes(2);
  stop();
});

it('a look still in flight for another workflow does not hold up the new one', async () => {
  mockApi.mockImplementationOnce(() => new Promise(() => undefined));
  const stopA = followOperator('a');
  stopA();
  mockApi.mockResolvedValue(st());
  const stopB = followOperator('b');
  await flush();
  expect(mockApi).toHaveBeenLastCalledWith('/api/workflows/b/operator');
  expect(useOperatorStatus.getState()).toMatchObject({ slug: 'b', loaded: true });
  stopB();
});

it('a double tap on start sends one request', async () => {
  mockApi.mockResolvedValue(st({ state: 'stopped' }));
  const stop = followOperator('wf');
  await flush();
  mockApi.mockClear();
  let answer!: (v: unknown) => void;
  mockApi.mockImplementationOnce(() => new Promise((r) => (answer = r)));
  const a = useOperatorStatus.getState().start();
  const b = useOperatorStatus.getState().start();
  answer(st({ state: 'starting' }));
  await Promise.all([a, b]);
  expect(mockApi).toHaveBeenCalledTimes(1);
  stop();
});
