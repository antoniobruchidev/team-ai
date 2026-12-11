import { DirectLink, chooseMode, onTvMessage } from './mode';

test('no TV address means relay; an https address means direct with host[:port]', () => {
  expect(chooseMode(null)).toEqual({ mode: 'relay' });
  expect(chooseMode('https://tv.example.com')).toEqual({ mode: 'direct', base: 'tv.example.com' });
  expect(chooseMode('https://tv.example.com:7443')).toEqual({ mode: 'direct', base: 'tv.example.com:7443' });
});

test('direct_failed asks for the relay; anything else does not', () => {
  const back = jest.fn();
  expect(onTvMessage('{"type":"direct_failed"}', back)).toBe(true);
  expect(back).toHaveBeenCalledTimes(1);
  expect(onTvMessage({ type: 'hello' }, back)).toBe(false);
  expect(onTvMessage('not json', back)).toBe(false);
  expect(back).toHaveBeenCalledTimes(1);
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
  expect(log).toEqual(['issue demo', 'send {"type":"direct","base":"tv.example.com","token":"t1"}']);
});

test('renewal at half the lifetime sends the new token, then revokes the old one', async () => {
  const { link, log } = setup();
  await link.start('demo', 'tv.example.com');
  log.length = 0;
  await jest.advanceTimersByTimeAsync(50_000);
  expect(log).toEqual(['issue demo', 'send {"type":"token","token":"t2"}', 'revoke t1']);
});

test('switchTo revokes the old token before issuing the new and sends a fresh direct message', async () => {
  const { link, log } = setup();
  await link.start('a', 'tv.example.com');
  log.length = 0;
  await link.switchTo('b');
  expect(log).toEqual(['revoke t1', 'issue b', 'send {"type":"direct","base":"tv.example.com","token":"t2"}']);
});

test('stop revokes and ends renewal', async () => {
  const { link, log } = setup();
  await link.start('a', 'tv.example.com');
  log.length = 0;
  await link.stop();
  await jest.advanceTimersByTimeAsync(200_000);
  expect(log).toEqual(['revoke t1']);
});
