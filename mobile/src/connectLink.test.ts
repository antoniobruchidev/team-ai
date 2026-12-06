import { linkProblem, pair, parseConnectLink } from './connectLink';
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
    expect(linkProblem('hello', 'android')).toBe('This is not a TeamAI connect link');
    expect(linkProblem('hello', 'ios')).toBe('This is not a TeamAI connect link');
  });
  it('refuses http on iPhone only', () => {
    const http = 'http://192.168.1.10:7440/login?token=t&pair=p';
    expect(linkProblem(http, 'ios')).toBe('The address must start with https');
    expect(linkProblem(http, 'android')).toBeNull();
  });
  it('accepts https on both', () => {
    expect(linkProblem(LINK, 'ios')).toBeNull();
    expect(linkProblem(LINK, 'android')).toBeNull();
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
});
