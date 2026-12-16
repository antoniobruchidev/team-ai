import { DirectLink, REVOKE_DELAY_MS, chooseMode, onTvMessage } from './mode';

test('no TV address means relay; an https address means direct with host[:port]', () => {
  expect(chooseMode(null)).toEqual({ mode: 'relay' });
  expect(chooseMode('https://tv.example.com')).toEqual({ mode: 'direct', base: 'tv.example.com' });
  expect(chooseMode('https://tv.example.com:7443')).toEqual({ mode: 'direct', base: 'tv.example.com:7443' });
});

test('direct_failed asks for the relay, direct_refused for a fresh token; with or without v', () => {
  const failed = jest.fn();
  const refused = jest.fn();
  const on = { directFailed: failed, directRefused: refused };
  expect(onTvMessage('{"type":"direct_failed"}', on)).toBe(true);
  expect(onTvMessage('{"type":"direct_failed","v":1}', on)).toBe(true);
  expect(failed).toHaveBeenCalledTimes(2);
  expect(onTvMessage({ type: 'direct_refused', v: 1 }, on)).toBe(true);
  expect(onTvMessage('{"type":"direct_refused"}', on)).toBe(true);
  expect(refused).toHaveBeenCalledTimes(2);
  expect(onTvMessage({ type: 'hello' }, on)).toBe(false);
  expect(onTvMessage('not json', on)).toBe(false);
  expect(failed).toHaveBeenCalledTimes(2);
  expect(refused).toHaveBeenCalledTimes(2);
});

function setup() {
  const log: string[] = [];
  let n = 0;
  const link = new DirectLink({
    send: (j) => void log.push(`send ${j}`),
    issue: async (slug) => {
      log.push(`issue ${slug}`);
      return { token: `t${++n}`, expires_in: 100 };
    },
    revoke: async (t) => void log.push(`revoke ${t}`),
  });
  return { link, log };
}

beforeEach(() => jest.useFakeTimers());
afterEach(() => jest.useRealTimers());

test('start tells the TV where to read the feed and with which token', async () => {
  const { link, log } = setup();
  await link.start('demo', 'tv.example.com');
  expect(log).toEqual(['issue demo', 'send {"type":"direct","v":1,"base":"tv.example.com","token":"t1"}']);
});

test('REVOKE_DELAY_MS is five seconds', () => {
  expect(REVOKE_DELAY_MS).toBe(5000);
});

test('renewal at half the lifetime sends the new token, then revokes the old one REVOKE_DELAY_MS later', async () => {
  const { link, log } = setup();
  await link.start('demo', 'tv.example.com');
  log.length = 0;
  await jest.advanceTimersByTimeAsync(50_000);
  expect(log).toEqual(['issue demo', 'send {"type":"token","v":1,"token":"t2"}']);
  await jest.advanceTimersByTimeAsync(REVOKE_DELAY_MS - 1);
  expect(log).toHaveLength(2); // the TV has time to take the new token first
  await jest.advanceTimersByTimeAsync(1);
  expect(log).toEqual(['issue demo', 'send {"type":"token","v":1,"token":"t2"}', 'revoke t1']);
});

test('switchTo issues and sends the new token first, and revokes the old one REVOKE_DELAY_MS later', async () => {
  const { link, log } = setup();
  await link.start('a', 'tv.example.com');
  log.length = 0;
  await link.switchTo('b');
  expect(log).toEqual(['issue b', 'send {"type":"direct","v":1,"base":"tv.example.com","token":"t2"}']);
  await jest.advanceTimersByTimeAsync(REVOKE_DELAY_MS);
  expect(log).toEqual(['issue b', 'send {"type":"direct","v":1,"base":"tv.example.com","token":"t2"}', 'revoke t1']);
  log.length = 0;
  await jest.advanceTimersByTimeAsync(45_000); // 50 s after the switch: renewal goes on for the new token only
  expect(log).toEqual(['issue b', 'send {"type":"token","v":1,"token":"t3"}']);
});

test('stop revokes and ends renewal', async () => {
  const { link, log } = setup();
  await link.start('a', 'tv.example.com');
  log.length = 0;
  await link.stop();
  await jest.advanceTimersByTimeAsync(200_000);
  expect(log).toEqual(['revoke t1']);
});

test('stop revokes at once, the token waiting for its delayed revoke too', async () => {
  const { link, log } = setup();
  await link.start('a', 'tv.example.com');
  await jest.advanceTimersByTimeAsync(50_000); // t2 sent, t1 waiting
  log.length = 0;
  await link.stop();
  expect(log.sort()).toEqual(['revoke t1', 'revoke t2']);
  await jest.advanceTimersByTimeAsync(200_000);
  expect(log).toHaveLength(2);
});

test('a switch that stop overtakes revokes the token it was issued', async () => {
  const log: string[] = [];
  let release!: () => void;
  let n = 0;
  const link = new DirectLink({
    send: (j) => void log.push(`send ${j}`),
    issue: async () => {
      const token = `t${++n}`;
      if (n === 2) await new Promise<void>((r) => (release = r));
      return { token, expires_in: 100 };
    },
    revoke: async (t) => void log.push(`revoke ${t}`),
  });
  await link.start('a', 'tv.example.com');
  log.length = 0;
  const switching = link.switchTo('b');
  await link.stop();
  release();
  await switching;
  expect(log.sort()).toEqual(['revoke t1', 'revoke t2']);
});
