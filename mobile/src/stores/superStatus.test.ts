import { api, ApiError } from '@/api';
import { followSuperStatus, useSuperStatus, SUPER_POLL_MS } from './superStatus';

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
const status = (over: object = {}) => ({ state: 'idle', dogs: false, dogs_blocked: null, ...over });

beforeEach(() => {
  jest.useFakeTimers();
  mockApi.mockReset();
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
  const stop = followSuperStatus(); // first load: slow, will say stopped
  mockApi.mockResolvedValueOnce(status({ state: 'idle' }));
  jest.advanceTimersByTime(SUPER_POLL_MS); // second load: fast, says running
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
  expect(mockApi).toHaveBeenLastCalledWith('/api/super/start', { method: 'POST', unlock: true });
  slow(status({ state: 'stopped' }));
  await flush();
  expect(useSuperStatus.getState().running).toBe(true);
  stop();
});

it('keeps a locked shell as error "locked"', async () => {
  mockApi.mockRejectedValueOnce(new ApiError(403, 'shell_locked', 'shell_locked'));
  await useSuperStatus.getState().start();
  expect(useSuperStatus.getState().error).toBe('locked');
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
