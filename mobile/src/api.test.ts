import { ApiError, api, apiRaw, socketUrl, userAgent } from './api';
import { answerCount, useReach } from './reach';
import { clearSession, saveSession } from './session';
import { setUnlock } from './unlockToken';

jest.mock('expo-secure-store', () => {
  const store = new Map<string, string>();
  return {
    getItemAsync: async (k: string) => store.get(k) ?? null,
    setItemAsync: async (k: string, v: string) => void store.set(k, v),
    deleteItemAsync: async (k: string) => void store.delete(k),
  };
});
jest.mock('expo-constants', () => ({ __esModule: true, default: { expoConfig: { version: '1.2.3' } } }));

import { Platform } from 'react-native';

const reply = (status: number, body: unknown = {}) =>
  (global.fetch = jest.fn().mockResolvedValue({
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
  }) as never);
const lastInit = () => (global.fetch as jest.Mock).mock.calls[0][1];
const lastUrl = () => (global.fetch as jest.Mock).mock.calls[0][0];

beforeEach(async () => {
  Platform.OS = 'android';
  setUnlock(null);
  await saveSession({ base: 'https://100.64.0.1:7443', token: 'tok', device: 'dev1' });
});

it('sends the bearer token and the device cookie, ignoring the cookie jar', async () => {
  reply(200, { ok: 1 });
  expect(await api('/api/workflows')).toEqual({ ok: 1 });
  expect(lastUrl()).toBe('https://100.64.0.1:7443/api/workflows');
  expect(lastInit().headers.Authorization).toBe('Bearer tok');
  expect(lastInit().headers.Cookie).toBe('harness_device=dev1');
  expect(lastInit().credentials).toBe('omit');
});

it("sends the app's User-Agent on Android", async () => {
  reply(200);
  await api('/x');
  expect(lastInit().headers['User-Agent']).toBe('TeamAI-App/1.2.3 (Android)');
});

it("sends the app's User-Agent on iOS", async () => {
  Platform.OS = 'ios';
  reply(200);
  await api('/x');
  expect(lastInit().headers['User-Agent']).toBe('TeamAI-App/1.2.3 (iOS)');
  expect(userAgent()).toBe('TeamAI-App/1.2.3 (iOS)');
});

it('sends no cookie when there is no device', async () => {
  await saveSession({ base: 'https://100.64.0.1:7443', token: 'tok', device: null });
  reply(200);
  await api('/x');
  expect(lastInit().headers).not.toHaveProperty('Cookie');
});

it('adds X-Shell-Unlock only when asked and held', async () => {
  reply(200);
  await api('/x', { unlock: true });
  expect(lastInit().headers).not.toHaveProperty('X-Shell-Unlock');
  setUnlock('u1');
  reply(200);
  await api('/x');
  expect(lastInit().headers).not.toHaveProperty('X-Shell-Unlock');
  reply(200);
  await api('/x', { unlock: true });
  expect(lastInit().headers['X-Shell-Unlock']).toBe('u1');
});

it('sends json bodies with a content type, and form data without one', async () => {
  reply(200);
  await api('/x', { method: 'POST', json: { a: 1 } });
  expect(lastInit().method).toBe('POST');
  expect(lastInit().headers['Content-Type']).toBe('application/json');
  expect(lastInit().body).toBe('{"a":1}');
  reply(200);
  const form = new FormData();
  await api('/x', { method: 'POST', body: form });
  expect(lastInit().headers).not.toHaveProperty('Content-Type');
  expect(lastInit().body).toBe(form);
});

it('turns a 403 {detail:{error}} into ApiError with that code', async () => {
  reply(403, { detail: { error: 'device_pending' } });
  await expect(api('/x')).rejects.toMatchObject({ status: 403, code: 'device_pending' });
  reply(403, { detail: { error: 'device_pending' } });
  await expect(api('/x')).rejects.toBeInstanceOf(ApiError);
});

it('keeps a plain-string detail as the message and a null code', async () => {
  reply(401, { detail: 'nope' });
  await expect(api('/x')).rejects.toMatchObject({ status: 401, code: null, message: 'nope' });
});

it('survives an error body that is not json', async () => {
  global.fetch = jest.fn().mockResolvedValue({ ok: false, status: 502, text: async () => '<html>' }) as never;
  await expect(api('/x')).rejects.toMatchObject({ status: 502, code: null });
});

it('returns undefined for 204', async () => {
  reply(204);
  expect(await api('/x')).toBeUndefined();
});

it('fails as signed out when there is no session', async () => {
  await clearSession();
  reply(200);
  await expect(api('/x')).rejects.toMatchObject({ status: 401 });
  expect(global.fetch).not.toHaveBeenCalled();
});

describe('socketUrl', () => {
  it('builds a wss URL with the token, plus the headers', () => {
    const { url, headers } = socketUrl('/ws/terminal');
    expect(url).toBe('wss://100.64.0.1:7443/ws/terminal?token=tok');
    expect(headers['User-Agent']).toBe('TeamAI-App/1.2.3 (Android)');
    expect(headers.Cookie).toBe('harness_device=dev1');
  });
  it('uses ws for an http base and appends to an existing query', () => {
    return saveSession({ base: 'http://192.168.1.10:7440', token: 'a b', device: null }).then(() => {
      const { url, headers } = socketUrl('/ws/x?id=1');
      expect(url).toBe('ws://192.168.1.10:7440/ws/x?id=1&token=a%20b');
      expect(headers).not.toHaveProperty('Cookie');
    });
  });
  it('adds unlock only when asked and held', () => {
    expect(socketUrl('/s', { unlock: true }).url).not.toContain('unlock=');
    setUnlock('u 1');
    expect(socketUrl('/s').url).not.toContain('unlock=');
    expect(socketUrl('/s', { unlock: true }).url).toBe('wss://100.64.0.1:7443/s?token=tok&unlock=u%201');
  });
  it('leaves the owner token out when asked (a TV socket carries its own)', () => {
    const { url, headers } = socketUrl('/ws/tv?tv=t1', { ownerToken: false });
    expect(url).toBe('wss://100.64.0.1:7443/ws/tv?tv=t1');
    expect(headers.Cookie).toBe('harness_device=dev1');
  });
});

it('joins the problems of a refusal into its message', async () => {
  reply(422, { detail: { problems: ['no key', 'no server'] } });
  await expect(api('/api/x')).rejects.toMatchObject({ status: 422, message: 'no key; no server', code: null });
});

/** A fetch that never answers on its own: it rejects only when its signal aborts. */
const hanging = () =>
  (global.fetch = jest.fn(
    (_url: string, init: { signal?: AbortSignal }) =>
      new Promise((_resolve, reject) => {
        init.signal?.addEventListener('abort', () => reject(new Error('The operation was aborted.')));
      }),
  ) as never);

describe('deadline', () => {
  afterEach(() => jest.useRealTimers());

  it('gives up after 15 s by default with a 408 "timeout", having fetched exactly once', async () => {
    jest.useFakeTimers();
    hanging();
    const done = api('/x', { method: 'POST', json: { a: 1 } }).catch((e) => e);
    await jest.advanceTimersByTimeAsync(14_999);
    expect(lastInit().signal.aborted).toBe(false);
    await jest.advanceTimersByTimeAsync(1);
    const e = await done;
    expect(e).toBeInstanceOf(ApiError);
    expect(e).toMatchObject({ status: 408, code: 'timeout', message: 'TeamAI did not answer in time' });
    expect(lastInit().signal.aborted).toBe(true);
    await jest.advanceTimersByTimeAsync(60_000);
    expect(global.fetch).toHaveBeenCalledTimes(1);
  });

  it('takes its own deadline from timeoutMs', async () => {
    jest.useFakeTimers();
    hanging();
    const done = api('/x', { timeoutMs: 270_000 }).catch((e) => e);
    await jest.advanceTimersByTimeAsync(269_999);
    expect(lastInit().signal.aborted).toBe(false);
    await jest.advanceTimersByTimeAsync(1);
    expect(await done).toMatchObject({ status: 408, code: 'timeout' });
  });

  it('covers reading the body too', async () => {
    jest.useFakeTimers();
    global.fetch = jest.fn().mockResolvedValue({ ok: true, status: 200, text: () => new Promise(() => undefined) }) as never;
    const done = api('/x').catch((e) => e);
    await jest.advanceTimersByTimeAsync(15_000);
    expect(await done).toMatchObject({ status: 408, code: 'timeout' });
  });

  it('turns a 200 whose body is not JSON into a 502 "Unexpected answer"', async () => {
    global.fetch = jest.fn().mockResolvedValue({ ok: true, status: 200, text: async () => '<html>' }) as never;
    await expect(api('/x')).rejects.toMatchObject({ status: 502, code: null, message: 'Unexpected answer' });
  });

  it('apiRaw gives up after 30 s with the same 408', async () => {
    jest.useFakeTimers();
    hanging();
    const done = apiRaw('/x').catch((e) => e);
    await jest.advanceTimersByTimeAsync(29_999);
    expect(lastInit().signal.aborted).toBe(false);
    await jest.advanceTimersByTimeAsync(1);
    expect(await done).toMatchObject({ status: 408, code: 'timeout' });
    expect(global.fetch).toHaveBeenCalledTimes(1);
  });
});

describe('reach', () => {
  afterEach(() => jest.useRealTimers());

  it('turns unreachable on a network failure and back on any HTTP answer, even a refusal', async () => {
    useReach.setState({ unreachable: false });
    global.fetch = jest.fn().mockRejectedValue(new TypeError('Network request failed')) as never;
    await expect(api('/x')).rejects.toBeInstanceOf(TypeError);
    expect(useReach.getState().unreachable).toBe(true);
    reply(500, { detail: 'boom' });
    await expect(api('/x')).rejects.toMatchObject({ status: 500 });
    expect(useReach.getState().unreachable).toBe(false);
  });

  it('counts the answers TeamAI itself gave: 2xx, not a refusal or a proxy\'s 502', async () => {
    const before = answerCount();
    reply(502, {});
    await expect(api('/api/super')).rejects.toBeDefined();
    reply(401, {});
    await expect(apiRaw('/api/super')).rejects.toBeDefined();
    expect(answerCount()).toBe(before);
    reply(200, {});
    await api('/api/super');
    await apiRaw('/api/super');
    expect(answerCount()).toBe(before + 2);
  });

  it('turns unreachable on a timeout, and a 200 clears it', async () => {
    jest.useFakeTimers();
    useReach.setState({ unreachable: false });
    hanging();
    const done = api('/x').catch((e) => e);
    await jest.advanceTimersByTimeAsync(15_000);
    await done;
    expect(useReach.getState().unreachable).toBe(true);
    reply(200, { ok: 1 });
    await api('/x');
    expect(useReach.getState().unreachable).toBe(false);
  });

  it('turns unreachable when the body never finishes, though the headers came', async () => {
    jest.useFakeTimers();
    useReach.setState({ unreachable: false });
    global.fetch = jest.fn().mockResolvedValue({ ok: true, status: 200, text: () => new Promise(() => undefined) }) as never;
    const done = api('/x').catch((e) => e);
    await jest.advanceTimersByTimeAsync(15_000);
    await done;
    expect(useReach.getState().unreachable).toBe(true);
  });

  it('apiRaw follows the same rule', async () => {
    useReach.setState({ unreachable: false });
    global.fetch = jest.fn().mockRejectedValue(new TypeError('Network request failed')) as never;
    await expect(apiRaw('/x')).rejects.toBeInstanceOf(TypeError);
    expect(useReach.getState().unreachable).toBe(true);
    reply(404, { detail: 'file not found' });
    await expect(apiRaw('/x')).rejects.toMatchObject({ status: 404 });
    expect(useReach.getState().unreachable).toBe(false);
  });
});

describe('apiRaw', () => {
  it('sends the same headers as api, with the unlock when asked and held, and returns the response', async () => {
    setUnlock('u1');
    const res = { ok: true, status: 200, headers: { get: () => 'image/png' }, text: async () => 'x' };
    global.fetch = jest.fn().mockResolvedValue(res) as never;
    expect(await apiRaw('/api/workflows/wf/files/1', { unlock: true })).toBe(res);
    expect(lastUrl()).toBe('https://100.64.0.1:7443/api/workflows/wf/files/1');
    expect(lastInit().method).toBe('GET');
    expect(lastInit().credentials).toBe('omit');
    expect(lastInit().headers).toEqual({
      'User-Agent': 'TeamAI-App/1.2.3 (Android)',
      Authorization: 'Bearer tok',
      Cookie: 'harness_device=dev1',
      'X-Shell-Unlock': 'u1',
    });
  });

  it('sends no unlock unless asked', async () => {
    setUnlock('u1');
    reply(200);
    await apiRaw('/x');
    expect(lastInit().headers).not.toHaveProperty('X-Shell-Unlock');
  });

  it('turns a refusal into ApiError like api', async () => {
    reply(404, { detail: 'file not found' });
    await expect(apiRaw('/x')).rejects.toMatchObject({ status: 404, message: 'file not found' });
  });

  it('refuses a body whose Content-Length is over the limit, before reading it', async () => {
    const text = jest.fn();
    const arrayBuffer = jest.fn();
    const res = (length: string | null) => ({ ok: true, status: 200, headers: { get: (k: string) => (k.toLowerCase() === 'content-length' ? length : null) }, text, arrayBuffer });
    global.fetch = jest.fn().mockResolvedValue(res('2001')) as never;
    await expect(apiRaw('/x', { maxBytes: 2000 })).rejects.toMatchObject({ status: 413, code: 'too_large' });
    global.fetch = jest.fn().mockResolvedValue(res('2000')) as never;
    await expect(apiRaw('/x', { maxBytes: 2000 })).resolves.toBeTruthy();
    global.fetch = jest.fn().mockResolvedValue(res(null)) as never;
    await expect(apiRaw('/x', { maxBytes: 2000 })).resolves.toBeTruthy();
    global.fetch = jest.fn().mockResolvedValue(res('99999')) as never;
    await expect(apiRaw('/x')).resolves.toBeTruthy();
    expect(text).not.toHaveBeenCalled();
    expect(arrayBuffer).not.toHaveBeenCalled();
  });

  it('fails as signed out when there is no session', async () => {
    await clearSession();
    reply(200);
    await expect(apiRaw('/x')).rejects.toMatchObject({ status: 401 });
    expect(global.fetch).not.toHaveBeenCalled();
  });
});
