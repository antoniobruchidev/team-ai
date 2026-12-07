import { api, ApiError } from '@/api';
import { getUnlock, setUnlock } from './unlockToken';
import { useUnlock, ensureUnlock, submitPassword, cancelUnlock, lapsed, lockShell, promptText, refusalMessage, resetUnlock } from './unlock';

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
const mockApi = api as jest.Mock;

beforeEach(() => {
  mockApi.mockReset();
  resetUnlock();
});

it('ensure resolves true at once when held, without a prompt', async () => {
  setUnlock('t1');
  expect(useUnlock.getState().held).toBe(true);
  await expect(ensureUnlock()).resolves.toBe(true);
  expect(useUnlock.getState().prompting).toBe(false);
});

it('two concurrent callers share one prompt and both get its outcome', async () => {
  mockApi.mockResolvedValue({ unlock: 'tok' });
  const a = ensureUnlock();
  const b = ensureUnlock();
  expect(useUnlock.getState().prompting).toBe(true);
  await submitPassword('pw');
  await expect(Promise.all([a, b])).resolves.toEqual([true, true]);
  expect(mockApi).toHaveBeenCalledTimes(1);
  expect(mockApi).toHaveBeenCalledWith('/api/shell/unlock', { method: 'POST', json: { password: 'pw' }, timeoutMs: 30_000 });
  expect(getUnlock()).toBe('tok');
  expect(useUnlock.getState()).toMatchObject({ held: true, prompting: false, error: null });
});

it('a wrong password keeps the sheet open with the refusal and still waits', async () => {
  mockApi.mockRejectedValueOnce(new ApiError(403, 'shell_wrong', 'shell_wrong'));
  let done = false;
  const p = ensureUnlock().then((v) => ((done = true), v));
  await submitPassword('bad');
  expect(useUnlock.getState()).toMatchObject({ prompting: true, busy: false, error: 'Wrong password.' });
  expect(done).toBe(false);
  mockApi.mockResolvedValueOnce({ unlock: 'tok' });
  await submitPassword('good');
  await expect(p).resolves.toBe(true);
  expect(useUnlock.getState().error).toBeNull();
});

it('cancel resolves false for every waiter and closes the sheet', async () => {
  const a = ensureUnlock();
  const b = ensureUnlock();
  cancelUnlock();
  await expect(Promise.all([a, b])).resolves.toEqual([false, false]);
  expect(useUnlock.getState()).toMatchObject({ prompting: false, error: null });
  expect(getUnlock()).toBeNull();
});

it('lapsed drops the unlock so the next ensure asks again', async () => {
  setUnlock('t1');
  lapsed();
  expect(getUnlock()).toBeNull();
  expect(useUnlock.getState().held).toBe(false);
  const p = ensureUnlock();
  expect(useUnlock.getState().prompting).toBe(true);
  cancelUnlock();
  await p;
  expect(() => lapsed()).not.toThrow();
});

it('lock calls the route with the unlock, then clears it', async () => {
  setUnlock('t1');
  mockApi.mockResolvedValue(undefined);
  await lockShell();
  expect(mockApi).toHaveBeenCalledWith('/api/shell/lock', { method: 'POST', unlock: true });
  expect(getUnlock()).toBeNull();
  expect(useUnlock.getState().held).toBe(false);
});

it('lock clears the unlock even when the call fails, and does nothing when none is held', async () => {
  setUnlock('t1');
  mockApi.mockRejectedValue(new Error('offline'));
  await lockShell();
  expect(getUnlock()).toBeNull();
  mockApi.mockClear();
  await lockShell();
  expect(mockApi).not.toHaveBeenCalled();
});

it('the held flag follows the token cleared elsewhere (sign-out)', () => {
  setUnlock('t1');
  expect(useUnlock.getState().held).toBe(true);
  setUnlock(null);
  expect(useUnlock.getState().held).toBe(false);
});

it('resetUnlock cancels a waiting prompt and clears the token', async () => {
  setUnlock(null);
  const p = ensureUnlock();
  resetUnlock();
  await expect(p).resolves.toBe(false);
  expect(useUnlock.getState().prompting).toBe(false);
});

it('the hook state exposes the shared interface', () => {
  const s = useUnlock.getState();
  expect(typeof s.ensure).toBe('function');
  expect(typeof s.lock).toBe('function');
  expect(typeof s.lapsed).toBe('function');
});

describe('refusalMessage', () => {
  const m = (code: string | null) => refusalMessage(new ApiError(409, code, code ?? 'x'));
  it.each([
    ['shell_wrong', 'Wrong password.'],
    ['shell_locked_out', 'This device is locked out after too many wrong passwords: clear it from the desktop (Settings → Devices).'],
    ['shell_host_limit', 'Too many wrong passwords on this machine in the last hour: try again later.'],
    ['shell_no_password', 'No shell password is set on the machine: run scripts/shell-password.sh there.'],
    ['shell_no_device', 'Device approval is off, so there is no device to unlock.'],
    ['shell_off', 'Shell handoffs are off on the machine.'],
  ])('%s', (code, text) => expect(m(code)).toBe(text));
  it('maps the counter-file refusals', () => {
    expect(m('shell_counters_corrupt')).toMatch(/shell_unlock_failures\.json/);
    expect(m('shell_counters_unwritable')).toMatch(/cannot be saved/);
  });
  it('falls back to the error text', () => {
    expect(refusalMessage(new Error('Network request failed'))).toBe('Network request failed');
    expect(refusalMessage('weird')).toBe('Could not unlock.');
  });
});

describe('a late answer', () => {
  const pending = () => {
    let ok!: (v: unknown) => void;
    let fail!: (e: unknown) => void;
    mockApi.mockImplementationOnce(() => new Promise((res, rej) => ((ok = res), (fail = rej))));
    return { ok: (v: unknown) => ok(v), fail: (e: unknown) => fail(e) };
  };

  it('is dropped after sign-out: no token, not held, nothing resolves late', async () => {
    const req = pending();
    let done: boolean | null = null;
    void ensureUnlock().then((v) => (done = v));
    const sub = submitPassword('pw');
    resetUnlock();
    await Promise.resolve();
    expect(done).toBe(false);
    req.ok({ unlock: 'old' });
    await sub;
    expect(getUnlock()).toBeNull();
    expect(useUnlock.getState().held).toBe(false);
    expect(mockApi).toHaveBeenCalledTimes(1); // no lock call with the dropped token
  });

  it('is dropped after cancel', async () => {
    const req = pending();
    const p = ensureUnlock();
    const sub = submitPassword('pw');
    cancelUnlock();
    await expect(p).resolves.toBe(false);
    req.ok({ unlock: 'old' });
    await sub;
    expect(getUnlock()).toBeNull();
    expect(useUnlock.getState()).toMatchObject({ held: false, prompting: false });
  });

  it('as a success does not resolve a new prompt', async () => {
    const req = pending();
    void ensureUnlock();
    const sub = submitPassword('pw');
    cancelUnlock();
    let done: boolean | null = null;
    void ensureUnlock().then((v) => (done = v));
    req.ok({ unlock: 'old' });
    await sub;
    expect(done).toBeNull();
    expect(getUnlock()).toBeNull();
    expect(useUnlock.getState()).toMatchObject({ prompting: true, busy: false });
  });

  it('as a failure writes no refusal under a new prompt', async () => {
    const req = pending();
    void ensureUnlock();
    const sub = submitPassword('pw');
    cancelUnlock();
    void ensureUnlock();
    req.fail(new ApiError(403, 'shell_wrong', 'shell_wrong'));
    await sub;
    expect(useUnlock.getState()).toMatchObject({ prompting: true, error: null });
  });
});

it('a caller joining the open sheet leaves its refusal showing', async () => {
  mockApi.mockRejectedValueOnce(new ApiError(403, 'shell_wrong', 'shell_wrong'));
  void ensureUnlock();
  await submitPassword('bad');
  void ensureUnlock();
  expect(useUnlock.getState().error).toBe('Wrong password.');
});

describe('the reason', () => {
  it('the sheet shows why it was opened; a caller joining it keeps the first reason; it goes when the sheet closes', async () => {
    const a = ensureUnlock('to start the super-operator');
    expect(useUnlock.getState().reason).toBe('to start the super-operator');
    const b = ensureUnlock('to let the dogs out');
    expect(useUnlock.getState().reason).toBe('to start the super-operator');
    cancelUnlock();
    await Promise.all([a, b]);
    expect(useUnlock.getState().reason).toBeNull();
  });
  it('promptText names the server and what follows', () => {
    expect(promptText('https://100.64.0.1:7443', 'to send to Super')).toEqual({
      title: 'Shell password for 100.64.0.1:7443',
      hint: 'Type it to send to Super.',
    });
    expect(promptText('https://100.64.0.1:7443', null).hint).toBe('Type the shell password for this machine.');
  });
});
