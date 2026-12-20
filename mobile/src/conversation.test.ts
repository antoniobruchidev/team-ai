import { createConversation, readiness } from './conversation';
import { connectTranscript } from './transcriptFeed';

jest.mock('./transcriptFeed', () => ({ connectTranscript: jest.fn() }));

const say = (id: string) => ({ id, kind: 'say', at: 1, text: id });
const step = (id: string, state = 'done') => ({ id, kind: 'step', at: 1, title: id, state });
const start = (entries: object[], over: object = {}) => ({ type: 'start', epoch: 1, available: true, entries, more: false, trimmed: false, ...over });

function setup() {
  const sent: object[] = [];
  const close = jest.fn();
  let handlers!: { onFrame(f: unknown): void; onClosed(code: number): void };
  (connectTranscript as jest.Mock).mockImplementation((_t, h) => {
    handlers = h;
    return { close, send: (m: object) => void sent.push(m) };
  });
  const c = createConversation();
  const onClosed = jest.fn();
  const stop = c.connect({ path: '/x' }, onClosed);
  return { c, sent, close, stop, onClosed, frame: (f: unknown) => handlers.onFrame(f), closed: (n: number) => handlers.onClosed(n), get: () => c.store.getState() };
}
const keys = (t: ReturnType<typeof setup>) => t.get().rows.map((r) => r.key);

describe('rows', () => {
  it('are newest first, and an untouched row is the same object after a put', () => {
    const t = setup();
    t.frame(start([say('a'), step('s1'), step('s2'), say('b'), step('s3', 'running')]));
    expect(keys(t)).toEqual(['s3', 'b', 's1', 'a']);
    const before = t.get().rows;
    t.frame({ type: 'put', epoch: 1, entries: [step('s3'), say('c')] });
    const after = t.get().rows;
    expect(after.map((r) => r.key)).toEqual(['c', 's3', 'b', 's1', 'a']);
    expect(after[1]).not.toBe(before[0]);
    expect(after.slice(2).every((r, i) => r === before[i + 1])).toBe(true);
  });
  it('a frame that changes nothing leaves the state alone', () => {
    const t = setup();
    t.frame(start([say('a')]));
    const before = t.get();
    t.frame({ type: 'put', epoch: 1, entries: [say('a')] });
    t.frame('junk');
    expect(t.get()).toBe(before);
  });
  it('a row of steps keeps its key and stays open when an older page adds to it', () => {
    const t = setup();
    t.frame(start([step('s3'), step('s4'), say('b')], { more: true }));
    t.c.toggleRow(t.get().rows[1]!);
    t.c.askOlder();
    t.frame({ type: 'older', epoch: 1, before: 's3', entries: [step('s1'), step('s2')], more: true, trimmed: false });
    expect(keys(t)).toEqual(['b', 's3']);
    expect(t.get().rows[1]).toMatchObject({ steps: [{ id: 's1' }, { id: 's2' }, { id: 's3' }, { id: 's4' }] });
    t.c.askOlder();
    t.frame({ type: 'older', epoch: 1, before: 's1', entries: [say('a'), step('s0')], more: false, trimmed: false });
    expect(keys(t)).toEqual(['b', 's3', 'a']);
    expect(t.get().open.has('row:s3')).toBe(true);
  });
});

describe('a reconnect', () => {
  it('leaves a reader far back where they are: the same rows, keys and opened steps', () => {
    const t = setup();
    t.frame(start([step('s3'), say('b'), say('c')], { more: true }));
    t.c.toggleRow(t.get().rows[2]!);
    t.c.askOlder();
    t.frame({ type: 'older', epoch: 1, before: 's3', entries: [say('a'), step('s2')], more: true, trimmed: false });
    const before = t.get();
    t.c.askOlder();
    t.frame(start([say('b'), say('c'), say('d')], { more: true }));
    expect(keys(t)).toEqual(['d', 'c', 'b', 's3', 'a']);
    expect(t.get().rows.slice(1).every((r, i) => r === before.rows[i])).toBe(true);
    expect(t.get().open).toBe(before.open);
    expect(t.get().starts).toBe(before.starts + 1);
    t.c.askOlder();
    expect(t.sent.slice(-2)).toEqual([{ older: 'a', epoch: 1 }, { older: 'a', epoch: 1 }]);
  });
});

describe('older pages', () => {
  it('are asked for once at a time, and again after the answer', () => {
    const t = setup();
    t.frame(start([say('c')], { more: true }));
    t.c.askOlder();
    t.c.askOlder();
    expect(t.sent).toEqual([{ older: 'c', epoch: 1 }]);
    t.frame({ type: 'older', epoch: 1, before: 'c', entries: [say('b')], more: true, trimmed: false });
    t.c.askOlder();
    expect(t.sent[1]).toEqual({ older: 'b', epoch: 1 });
  });
  it('a request without an answer is forgotten at the next start, also of the same epoch', () => {
    const t = setup();
    t.frame(start([say('c')], { more: true }));
    t.c.askOlder();
    t.frame(start([say('c')], { more: true }));
    t.c.askOlder();
    expect(t.sent).toHaveLength(2);
  });
  it('are not asked for when there are none, or nothing was heard yet', () => {
    const t = setup();
    t.c.askOlder();
    t.frame(start([say('c')]));
    t.c.askOlder();
    expect(t.sent).toEqual([]);
  });
  it('a page that brings nothing is not asked for over and over', () => {
    const t = setup();
    t.frame(start([say('c')], { more: true }));
    t.c.askOlder();
    t.frame({ type: 'older', epoch: 1, before: 'c', entries: [], more: true, trimmed: false });
    t.c.askOlder();
    expect(t.sent).toHaveLength(1);
  });
});

describe('opened steps', () => {
  it('asks for the details and holds the answer', () => {
    const t = setup();
    t.frame(start([step('s1')]));
    t.c.askDetails('s1');
    expect(t.sent).toEqual([{ step: 's1', epoch: 1 }]);
    t.frame({ type: 'step', epoch: 1, id: 's1', input: 'in', output: 'out' });
    expect(t.get().details.get('s1')).toEqual({ input: 'in', output: 'out', dropped: false });
    t.frame({ type: 'step', epoch: 1, id: 's1', input: '', output: '', dropped: true });
    expect(t.get().details.get('s1')).toEqual({ input: '', output: '', dropped: true });
  });
  it('drops an answer of another conversation, or of an odd shape', () => {
    const t = setup();
    t.frame(start([step('s1')]));
    t.frame({ type: 'step', epoch: 2, id: 's1', input: 'in', output: 'out' });
    t.frame({ type: 'step', epoch: 1, id: 's1', input: 3, output: 'out' });
    expect(t.get().details.size).toBe(0);
  });
  it('each start is counted, so an opened step asks again; what is held stays only in the same conversation', () => {
    const t = setup();
    t.frame(start([step('s1')]));
    t.c.toggleRow(t.get().rows[0]!);
    t.frame({ type: 'step', epoch: 1, id: 's1', input: 'in', output: '' });
    const n = t.get().starts;
    t.frame(start([step('s1')]));
    expect(t.get().starts).toBe(n + 1);
    expect(t.get().details.size).toBe(1);
    expect(t.get().open.size).toBe(2);
    t.frame(start([step('s1')], { epoch: 2 }));
    expect(t.get()).toMatchObject({ starts: n + 2 });
    expect(t.get().details.size).toBe(0);
    expect(t.get().open.size).toBe(0);
  });
  it('a lone step opens on its details at once, and one of several only after the list', () => {
    const t = setup();
    t.frame(start([step('s1'), say('a'), step('s2'), step('s3')]));
    const [many, , lone] = t.get().rows;
    t.c.toggleRow(lone!);
    expect([...t.get().open].sort()).toEqual(['row:s1', 'step:s1']);
    t.c.toggleRow(lone!);
    expect(t.get().open.size).toBe(0);
    t.c.toggleRow(many!);
    expect([...t.get().open]).toEqual(['row:s2']);
    t.c.toggleStep('s3');
    expect(t.get().open.has('step:s3')).toBe(true);
  });
});

describe('readiness', () => {
  it('tells not yet from never', () => {
    const t = setup();
    expect(readiness(t.get())).toBe('unknown');
    t.frame(start([], { epoch: 0, available: false }));
    expect(readiness(t.get())).toBe('none');
    t.frame(start([], { epoch: 3, available: false }));
    expect(readiness(t.get())).toBe('broken');
    t.frame(start([]));
    expect(readiness(t.get())).toBe('ready');
  });
  it('the end of the feed means it cannot be shown, until the feed is opened afresh', () => {
    const t = setup();
    t.frame(start([say('a')]));
    t.closed(4403);
    expect(t.onClosed).toHaveBeenCalledWith(4403);
    expect(readiness(t.get())).toBe('broken');
    t.stop();
    expect(t.close).toHaveBeenCalled();
    t.c.connect({ path: '/x' }, jest.fn());
    expect(readiness(t.get())).toBe('ready'); // what was read stays until the new start
    expect(t.get().talk.entries).toHaveLength(1);
  });
});
