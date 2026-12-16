import { ChunkJoiner } from './chunks';
import { Relay, type WebSocketLike } from './relay';

class FakeSocket implements WebSocketLike {
  onmessage: WebSocketLike['onmessage'] = null;
  onclose: WebSocketLike['onclose'] = null;
  closed = false;
  constructor(public path: string, private log: string[]) {}
  close() {
    this.closed = true;
    this.log.push(`close ${this.path}`);
  }
  say(data: string) {
    this.onmessage?.({ data });
  }
  drop(code?: number) {
    this.onclose?.({ code });
  }
}

function setup() {
  const log: string[] = [];
  const sent: string[] = [];
  const sockets: FakeSocket[] = [];
  let n = 0;
  const relay = new Relay({
    send: (j) => void sent.push(j),
    open: (path) => {
      log.push(`open ${path}`);
      const s = new FakeSocket(path, log);
      sockets.push(s);
      return s;
    },
    issue: async (slug) => {
      log.push(`issue ${slug}`);
      return { token: `t${++n}`, expires_in: 100 };
    },
    revoke: async (t) => void log.push(`revoke ${t}`),
    onRefused: () => void log.push('refused'),
  });
  return { relay, log, sent, sockets };
}

beforeEach(() => jest.useFakeTimers());
afterEach(() => jest.useRealTimers());

test('start issues a token and opens the feed with inline media', async () => {
  const { relay, log } = setup();
  await relay.start('demo');
  expect(log).toEqual(['issue demo', 'open /ws/tv?tv=t1&media=inline']);
});

test('a big feed message reaches the TV as chunks that join to the same message', async () => {
  const { relay, sent, sockets } = setup();
  await relay.start('demo');
  const big = JSON.stringify({ type: 'snapshot', text: 'x"'.repeat(100_000) });
  sockets[0].say(big);
  expect(sent.length).toBeGreaterThan(3);
  const joiner = new ChunkJoiner();
  const whole = sent.map((p) => joiner.push(p)).filter((r) => r !== null);
  expect(whole).toEqual([big]);
});

test('switchTo closes and revokes the old feed before the new token is issued and opened', async () => {
  const { relay, log } = setup();
  await relay.start('a');
  log.length = 0;
  await relay.switchTo('b');
  expect(log).toEqual(['close /ws/tv?tv=t1&media=inline', 'revoke t1', 'issue b', 'open /ws/tv?tv=t2&media=inline']);
});

test('stop closes and revokes, and stops reconnecting', async () => {
  const { relay, log, sockets } = setup();
  await relay.start('a');
  log.length = 0;
  await relay.stop();
  expect(log).toEqual(['close /ws/tv?tv=t1&media=inline', 'revoke t1']);
  jest.advanceTimersByTime(120_000);
  expect(sockets).toHaveLength(1);
});

test('an unexpected close reconnects with backoff on the same token', async () => {
  const { relay, log, sockets } = setup();
  await relay.start('a');
  sockets[0].drop(1006);
  expect(sockets).toHaveLength(1);
  jest.advanceTimersByTime(1000);
  expect(sockets).toHaveLength(2);
  sockets[1].drop(1006);
  jest.advanceTimersByTime(1000);
  expect(sockets).toHaveLength(2);
  jest.advanceTimersByTime(1000);
  expect(sockets).toHaveLength(3);
  expect(log.filter((l) => l.startsWith('open'))).toEqual(Array(3).fill('open /ws/tv?tv=t1&media=inline'));
});

test('gone is forwarded and the close after it is not retried', async () => {
  const { relay, sent, sockets } = setup();
  await relay.start('a');
  sockets[0].say('{"type":"gone"}');
  expect(new ChunkJoiner().push(sent[0])).toBe('{"type":"gone"}');
  sockets[0].drop(4404);
  jest.advanceTimersByTime(60_000);
  expect(sockets).toHaveLength(1);
});

test('a revoked token (4401) is not retried, and is reported', async () => {
  const { relay, log, sockets } = setup();
  await relay.start('a');
  sockets[0].drop(4401);
  jest.advanceTimersByTime(60_000);
  expect(sockets).toHaveLength(1);
  expect(log.filter((l) => l === 'refused')).toHaveLength(1);
});

test('other closes, gone and stop are not reported as refused', async () => {
  const { relay, log, sockets } = setup();
  await relay.start('a');
  sockets[0].drop(1006);
  await jest.advanceTimersByTimeAsync(1000);
  sockets[1].say('{"type":"gone"}');
  sockets[1].drop(4401);
  await relay.stop();
  expect(log).not.toContain('refused');
});

test('the token is renewed at half its lifetime and the old one revoked; a reconnect then uses the new one', async () => {
  const { relay, log, sockets } = setup();
  await relay.start('a');
  log.length = 0;
  await jest.advanceTimersByTimeAsync(50_000);
  expect(log).toEqual(['issue a', 'revoke t1']);
  sockets[0].drop(1006);
  await jest.advanceTimersByTimeAsync(1000);
  expect(log.at(-1)).toBe('open /ws/tv?tv=t2&media=inline');
});

test('after a renewal, a 4401 on the old socket reconnects at once with the new token and is not reported', async () => {
  const { relay, log, sockets } = setup();
  await relay.start('a');
  await jest.advanceTimersByTimeAsync(50_000); // renewed: t2 issued, t1 revoked
  log.length = 0;
  sockets[0].drop(4401);
  expect(log).toEqual(['open /ws/tv?tv=t2&media=inline']);
  expect(sockets).toHaveLength(2);
});

test('a 4401 on the current token after a renewal is reported', async () => {
  const { relay, log, sockets } = setup();
  await relay.start('a');
  await jest.advanceTimersByTimeAsync(50_000);
  sockets[0].drop(4401);
  log.length = 0;
  sockets[1].drop(4401);
  expect(log).toEqual(['refused']);
});

test('chunk ids carry a prefix of their own per relay, so two relays never share an id', async () => {
  const a = setup();
  const b = setup();
  await a.relay.start('demo');
  await b.relay.start('demo');
  a.sockets[0].say('{"type":"keepalive","v":1}');
  b.sockets[0].say('{"type":"keepalive","v":1}');
  const idA = JSON.parse(a.sent[0]).id as string;
  const idB = JSON.parse(b.sent[0]).id as string;
  expect(idA).not.toBe(idB);
  expect(idA).toMatch(/^[a-z0-9]+-m1$/);
});
