import { connectQuestion, isRepeatScan, linkProblem, pair, pairOutcome, pairProblem, parseConnectLink } from './connectLink';
import { loadSession, clearSession } from './session';

jest.mock('expo-secure-store', () => {
  const store = new Map<string, string>();
  return {
    getItemAsync: async (k: string) => store.get(k) ?? null,
    setItemAsync: async (k: string, v: string) => void store.set(k, v),
    deleteItemAsync: async (k: string) => void store.delete(k),
  };
});

const LINK = 'https://100.64.0.1:7443/login?token=t&pair=p';

describe('parseConnectLink', () => {
  it('reads base, token and pair', () => {
    expect(parseConnectLink(LINK)).toEqual({ base: 'https://100.64.0.1:7443', token: 't', pair: 'p' });
  });
  it('accepts a link with no pair', () => {
    expect(parseConnectLink('http://192.168.1.10:7440/login?token=abc')).toEqual({
      base: 'http://192.168.1.10:7440',
      token: 'abc',
      pair: '',
    });
  });
  it('refuses other paths, other schemes and missing tokens', () => {
    for (const bad of [
      'https://100.64.0.1/api/x?token=t',
      'ftp://100.64.0.1/login?token=t',
      'javascript:alert(1)',
      'https://100.64.0.1/login?pair=p',
      'https://100.64.0.1/login?token=',
      'https://user@100.64.0.1/login?token=t',
      '',
    ]) {
      expect(parseConnectLink(bad)).toBeNull();
    }
  });
  it('drops a trailing slash and any path from the base', () => {
    expect(parseConnectLink('https://100.64.0.1:7443/login/?token=t&pair=p')?.base).toBe('https://100.64.0.1:7443');
    expect(parseConnectLink(`  ${LINK}\n`)?.base).toBe('https://100.64.0.1:7443');
  });
  it('decodes percent escapes', () => {
    expect(parseConnectLink('https://100.64.0.1/login?token=a%2Bb&pair=c%20d')).toEqual({
      base: 'https://100.64.0.1',
      token: 'a+b',
      pair: 'c d',
    });
  });
});

describe('linkProblem', () => {
  it('says a non-link is not a connect link', () => {
    expect(linkProblem('hello')).toBe('This is not a TeamAI connect link');
  });
  it('refuses plain http', () => {
    expect(linkProblem('http://192.168.1.10:7440/login?token=t&pair=p')).toBe('The address must start with https');
  });
  it('accepts https', () => {
    expect(linkProblem(LINK)).toBeNull();
  });
});

describe('pairOutcome', () => {
  it('reports a denied device', () => {
    expect(pairOutcome('denied')).toEqual({ problem: 'The owner denied this device' });
  });
  it('has no problem for pending or a session', () => {
    expect(pairOutcome('pending')).toBeNull();
    expect(pairOutcome({ base: 'https://100.64.0.1', token: 't', device: null })).toBeNull();
  });
});

describe('isRepeatScan', () => {
  it('is a repeat only for the same data as the last attempt', () => {
    expect(isRepeatScan(null, 'a')).toBe(false);
    expect(isRepeatScan('a', 'b')).toBe(false);
    expect(isRepeatScan('a', 'a')).toBe(true);
  });
});

describe('pair', () => {
  const link = { base: 'https://100.64.0.1:7443', token: 't', pair: 'p' };
  const answer = (status: number, body: unknown) =>
    (global.fetch = jest.fn().mockResolvedValue({ ok: status < 300, status, json: async () => body }) as never);

  beforeEach(() => clearSession());

  it('posts the code with the bearer token and no cookie jar, and saves an allowed session', async () => {
    answer(200, { device: 'd1', state: 'allowed' });
    const result = await pair(link);
    expect(result).toEqual({ base: link.base, token: 't', device: 'd1' });
    const [url, init] = (global.fetch as jest.Mock).mock.calls[0];
    expect(url).toBe('https://100.64.0.1:7443/api/login/pair');
    expect(init.method).toBe('POST');
    expect(init.credentials).toBe('omit');
    expect(init.headers.Authorization).toBe('Bearer t');
    expect(init.headers['User-Agent']).toMatch(/^TeamAI-App\//);
    expect(JSON.parse(init.body)).toEqual({ pair: 'p' });
    expect(await loadSession()).toEqual({ base: link.base, token: 't', device: 'd1' });
  });
  it('saves the session for a pending device so the waiting screen can poll', async () => {
    answer(200, { device: 'd2', state: 'pending' });
    expect(await pair(link)).toBe('pending');
    expect(await loadSession()).toEqual({ base: link.base, token: 't', device: 'd2' });
  });
  it('saves nothing for a denied device', async () => {
    answer(200, { device: 'd3', state: 'denied' });
    expect(await pair(link)).toBe('denied');
    expect(await loadSession()).toBeNull();
  });
  it('accepts a server with no device gate', async () => {
    answer(200, { device: null, state: 'allowed' });
    expect(await pair(link)).toEqual({ base: link.base, token: 't', device: null });
  });
  it('throws on a bad token', async () => {
    answer(403, { detail: 'bad token' });
    await expect(pair(link)).rejects.toMatchObject({ status: 403 });
    expect(await loadSession()).toBeNull();
  });
  it('throws when the state is missing or unknown, and saves nothing', async () => {
    answer(200, { device: 'd4' });
    await expect(pair(link)).rejects.toBeInstanceOf(Error);
    answer(200, { device: 'd4', state: 'maybe' });
    await expect(pair(link)).rejects.toBeInstanceOf(Error);
    expect(await loadSession()).toBeNull();
  });
  it('gives up after 30 s with a 408, posts once and saves nothing', async () => {
    jest.useFakeTimers();
    try {
      global.fetch = jest.fn(
        (_url: string, init: { signal?: AbortSignal }) =>
          new Promise((_resolve, reject) => init.signal?.addEventListener('abort', () => reject(new Error('aborted')))),
      ) as never;
      const done = pair(link).catch((e) => e);
      await jest.advanceTimersByTimeAsync(29_999);
      expect((global.fetch as jest.Mock).mock.calls[0][1].signal.aborted).toBe(false);
      await jest.advanceTimersByTimeAsync(1);
      expect(await done).toMatchObject({ status: 408, code: 'timeout' });
      await jest.advanceTimersByTimeAsync(60_000);
      expect(global.fetch).toHaveBeenCalledTimes(1);
      expect(await loadSession()).toBeNull();
    } finally {
      jest.useRealTimers();
    }
  });
});

describe('connectQuestion', () => {
  it('names the host and port only, never the token or the code', () => {
    const q = connectQuestion({ base: 'https://100.64.0.1:7443', token: 'secret', pair: 'code' });
    expect(q).toBe('Connect to 100.64.0.1:7443?');
    expect(q).not.toContain('secret');
    expect(q).not.toContain('code');
  });
});

describe('pairProblem', () => {
  const { ApiError } = require('./api');
  it.each([404, 405])('says the server is too old when it has no pairing route (%i)', (status) => {
    expect(pairProblem(new ApiError(status, null, 'x'))).toMatch(/too old for the app/);
  });
  it('blames the link for a refusal', () => {
    expect(pairProblem(new ApiError(403, null, 'x'))).toMatch(/^Could not sign in with this link/);
  });
  it('says so when nothing answered', () => {
    expect(pairProblem(new ApiError(408, 'timeout', 'x'))).toMatch(/did not answer in time/);
    expect(pairProblem(new Error('fetch failed'))).toMatch(/^Cannot reach TeamAI at this address/);
  });
});
