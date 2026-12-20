import { api, ApiError } from '@/api';
import { ensureUnlock, lapsed } from '@/unlock';
import { followSuperStatus, useSuperStatus, SUPER_POLL_MS } from './superStatus';
import { useUi } from './ui';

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
  return { api: jest.fn(), ApiError, SLOW_TIMEOUT_MS: 30_000 };
});

jest.mock('@/unlock', () => ({ ensureUnlock: jest.fn(), lapsed: jest.fn() }));

const mockApi = api as jest.Mock;
const mockEnsure = ensureUnlock as jest.Mock;
const mockLapsed = lapsed as jest.Mock;
const status = (over: object = {}) => ({ state: 'idle', dogs: false, dogs_blocked: null, ...over });

beforeEach(() => {
  jest.useFakeTimers();
  mockApi.mockReset();
  mockEnsure.mockReset().mockResolvedValue(true);
  mockLapsed.mockReset();
  useSuperStatus.setState({ running: false, dogs: false, dogsBlocked: null, error: null, loaded: false });
});
afterEach(() => jest.useRealTimers());

const flush = async () => {
  for (let i = 0; i < 5; i++) await Promise.resolve();
};

it('maps the status: running unless stopped, dogs and the reason it is blocked', async () => {
  mockApi.mockResolvedValue(status({ state: 'busy', dogs: true, dogs_blocked: 'because' }));
  const stop = followSuperStatus();
  await flush();
  expect(useSuperStatus.getState()).toMatchObject({ running: true, dogs: true, dogsBlocked: 'because', loaded: true });
  stop();
});

it('gives the state and whether the agent waits; an older TeamAI does not say so', async () => {
  mockApi.mockResolvedValueOnce(status({ state: 'starting', waiting: true })).mockResolvedValueOnce(status({ state: 'busy' }));
  const stop = followSuperStatus();
  await flush();
  expect(useSuperStatus.getState()).toMatchObject({ state: 'starting', waiting: true });
  jest.advanceTimersByTime(SUPER_POLL_MS);
  await flush();
  expect(useSuperStatus.getState()).toMatchObject({ state: 'busy', waiting: false });
  stop();
});

it('polls once for two subscribers', async () => {
  mockApi.mockResolvedValue(status());
  const a = followSuperStatus();
  const b = followSuperStatus();
  await flush();
  expect(mockApi).toHaveBeenCalledTimes(1);
  jest.advanceTimersByTime(SUPER_POLL_MS);
  await flush();
  expect(mockApi).toHaveBeenCalledTimes(2);
  a();
  jest.advanceTimersByTime(SUPER_POLL_MS);
  await flush();
  expect(mockApi).toHaveBeenCalledTimes(3);
  b();
});

it('stop clears the timer', async () => {
  mockApi.mockResolvedValue(status());
  const stop = followSuperStatus();
  await flush();
  stop();
  mockApi.mockClear();
  jest.advanceTimersByTime(SUPER_POLL_MS * 3);
  await flush();
  expect(mockApi).not.toHaveBeenCalled();
});

it('drops a slow old answer that arrives after a newer one', async () => {
  let slow!: (v: unknown) => void;
  mockApi.mockImplementationOnce(() => new Promise((r) => (slow = r)));
  const first = followSuperStatus(); // first load: slow, will say stopped
  first(); // nobody follows: the slow look is forgotten
  mockApi.mockResolvedValueOnce(status({ state: 'idle' }));
  const stop = followSuperStatus(); // a new look: fast, says running
  await flush();
  expect(useSuperStatus.getState().running).toBe(true);
  slow(status({ state: 'stopped' }));
  await flush();
  expect(useSuperStatus.getState().running).toBe(true);
  stop();
});

it('start sends the shell unlock and stores the answer, dropping an older poll', async () => {
  let slow!: (v: unknown) => void;
  mockApi.mockImplementationOnce(() => new Promise((r) => (slow = r)));
  const stop = followSuperStatus();
  mockApi.mockResolvedValueOnce(status({ state: 'idle' }));
  await useSuperStatus.getState().start();
  expect(mockApi).toHaveBeenLastCalledWith('/api/super/start', { method: 'POST', unlock: true, timeoutMs: 30_000 });
  slow(status({ state: 'stopped' }));
  await flush();
  expect(useSuperStatus.getState().running).toBe(true);
  stop();
});

it('keeps a locked shell as error "locked" after one retry', async () => {
  mockApi.mockRejectedValue(new ApiError(403, 'shell_locked', 'shell_locked'));
  await useSuperStatus.getState().start();
  expect(useSuperStatus.getState().error).toBe('locked');
  expect(mockApi).toHaveBeenCalledTimes(2);
});

it('start and setDogs(true) ask for the unlock first; cancelled does nothing and leaves no error', async () => {
  mockEnsure.mockResolvedValue(false);
  await useSuperStatus.getState().start();
  await useSuperStatus.getState().setDogs(true);
  expect(mockEnsure).toHaveBeenCalledTimes(2);
  expect(mockApi).not.toHaveBeenCalled();
  expect(useSuperStatus.getState().error).toBeNull();
});

it('stop and setDogs(false) never ask', async () => {
  mockApi.mockResolvedValue(status());
  await useSuperStatus.getState().stop();
  await useSuperStatus.getState().setDogs(false);
  expect(mockEnsure).not.toHaveBeenCalled();
});

it('a lapsed unlock (shell_locked) drops it, asks again and retries once', async () => {
  mockApi.mockRejectedValueOnce(new ApiError(403, 'shell_locked', 'shell_locked'));
  mockApi.mockResolvedValueOnce(status({ state: 'idle' }));
  await useSuperStatus.getState().start();
  expect(mockLapsed).toHaveBeenCalledTimes(1);
  expect(mockEnsure).toHaveBeenCalledTimes(2);
  expect(mockApi).toHaveBeenCalledTimes(2);
  expect(useSuperStatus.getState()).toMatchObject({ running: true, error: null });
});

it('cancelling the second prompt after a lapse stops quietly', async () => {
  mockEnsure.mockResolvedValueOnce(true).mockResolvedValueOnce(false);
  mockApi.mockRejectedValueOnce(new ApiError(403, 'shell_locked', 'shell_locked'));
  await useSuperStatus.getState().start();
  expect(mockApi).toHaveBeenCalledTimes(1);
  expect(useSuperStatus.getState().error).toBeNull();
});

it('keeps another failure as its message, and a later success clears it', async () => {
  mockApi.mockRejectedValueOnce(new ApiError(409, null, 'it is busy'));
  await useSuperStatus.getState().stop();
  expect(useSuperStatus.getState().error).toBe('it is busy');
  mockApi.mockResolvedValueOnce(status({ state: 'stopped' }));
  await useSuperStatus.getState().stop();
  expect(useSuperStatus.getState().error).toBeNull();
  expect(mockApi).toHaveBeenLastCalledWith('/api/super/stop', { method: 'POST' });
});

it('setDogs(true) sends the unlock, setDogs(false) does not', async () => {
  mockApi.mockResolvedValue(status({ state: 'idle', dogs: true }));
  await useSuperStatus.getState().setDogs(true);
  expect(mockApi).toHaveBeenLastCalledWith('/api/super/dogs', { method: 'POST', json: { on: true }, unlock: true });
  expect(useSuperStatus.getState().dogs).toBe(true);
  mockApi.mockResolvedValue(status({ state: 'idle', dogs: false }));
  await useSuperStatus.getState().setDogs(false);
  expect(mockApi).toHaveBeenLastCalledWith('/api/super/dogs', { method: 'POST', json: { on: false } });
  expect(useSuperStatus.getState().dogs).toBe(false);
});

it('a cancelled prompt clears an older error', async () => {
  useSuperStatus.setState({ error: 'it is busy' });
  mockEnsure.mockResolvedValue(false);
  await useSuperStatus.getState().start();
  expect(useSuperStatus.getState().error).toBeNull();
});

it('skips a tick while the last look is still in flight', async () => {
  let answer!: (v: unknown) => void;
  mockApi.mockImplementationOnce(() => new Promise((r) => (answer = r)));
  const stop = followSuperStatus();
  jest.advanceTimersByTime(SUPER_POLL_MS);
  jest.advanceTimersByTime(SUPER_POLL_MS);
  await flush();
  expect(mockApi).toHaveBeenCalledTimes(1);
  mockApi.mockResolvedValue(status());
  answer(status());
  await flush();
  jest.advanceTimersByTime(SUPER_POLL_MS);
  await flush();
  expect(mockApi).toHaveBeenCalledTimes(2);
  stop();
});

it('start waits up to 30 s', async () => {
  mockApi.mockResolvedValue(status());
  await useSuperStatus.getState().start();
  expect(mockApi).toHaveBeenLastCalledWith('/api/super/start', { method: 'POST', unlock: true, timeoutMs: 30_000 });
});

it('a timeout is never sent again, even after a lapsed unlock was asked for', async () => {
  mockApi.mockRejectedValue(new ApiError(408, 'timeout', 'TeamAI did not answer in time'));
  await useSuperStatus.getState().start();
  await useSuperStatus.getState().stop();
  await useSuperStatus.getState().setDogs(true);
  expect(mockApi).toHaveBeenCalledTimes(3);
  expect(mockLapsed).not.toHaveBeenCalled();
  expect(useSuperStatus.getState().error).toBe('TeamAI did not answer in time');
});

it('says why it asks: starting, or letting the dogs out', async () => {
  mockApi.mockResolvedValue(status());
  await useSuperStatus.getState().start();
  await useSuperStatus.getState().setDogs(true);
  expect(mockEnsure.mock.calls).toEqual([['to start the super-operator'], ['to let the dogs out']]);
});

it('a double tap sends one request', async () => {
  let answer!: (v: unknown) => void;
  mockApi.mockImplementationOnce(() => new Promise((r) => (answer = r)));
  const a = useSuperStatus.getState().stop();
  const b = useSuperStatus.getState().stop();
  const c = useSuperStatus.getState().start();
  answer(status({ state: 'stopped' }));
  await Promise.all([a, b, c]);
  expect(mockApi).toHaveBeenCalledTimes(1);
  mockApi.mockResolvedValue(status());
  await useSuperStatus.getState().stop();
  expect(mockApi).toHaveBeenCalledTimes(2);
});

describe('turning it off', () => {
  beforeEach(() => useUi.setState({ superOpen: true }));

  it('closes the pane, so the Operator under it shows', async () => {
    useSuperStatus.setState({ running: true, loaded: true });
    mockApi.mockResolvedValue(status({ state: 'stopped' }));
    await useSuperStatus.getState().stop();
    expect(useUi.getState().superOpen).toBe(false);
  });

  it('keeps the pane open when the stop failed, so its error shows', async () => {
    useSuperStatus.setState({ running: true, loaded: true });
    mockApi.mockRejectedValue(new ApiError(500, null, 'boom'));
    await useSuperStatus.getState().stop();
    expect(useUi.getState().superOpen).toBe(true);
    expect(useSuperStatus.getState().error).toBe('boom');
  });

  it('turning the dogs off leaves the pane open', async () => {
    mockApi.mockResolvedValue(status());
    await useSuperStatus.getState().setDogs(false);
    expect(useUi.getState().superOpen).toBe(true);
  });
});
