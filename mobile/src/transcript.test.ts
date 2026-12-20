import { applyFrame, emptyTalk, openAsk, rowsOf, stepsLine, troubleLine, type Entry, type Talk } from './transcript';

const step = (id: string, title: string, state = 'done') => ({ id, kind: 'step', at: 1, title, state }) as Entry;
const say = (id: string, text = id) => ({ id, kind: 'say', at: 1, text }) as Entry;
const ids = (talk: Talk) => talk.entries.map((e) => e.id).join();
const start = (entries: unknown, more: object = {}) => ({
  type: 'start', epoch: 2, available: true, entries, more: true, trimmed: false, ...more,
});
const put = (entries: unknown, more: object = {}) => ({ type: 'put', epoch: 2, entries, ...more });
const older = (before: unknown, entries: unknown, more: object = {}) => ({
  type: 'older', epoch: 2, before, entries, more: false, trimmed: false, ...more,
});
const talkOf = (...entries: Entry[]) => applyFrame(emptyTalk, start(entries));

describe('rowsOf', () => {
  test('steps in a row share one row, and anything between splits them', () => {
    const rows = rowsOf([say('a'), step('b', 'Read x'), step('c', 'Ran: y'), say('d'), step('e', 'Read z')]);
    expect(rows.map((r) => (r.type === 'steps' ? r.steps.map((s) => s.id).join() : r.entry.id))).toEqual(['a', 'b,c', 'd', 'e']);
    expect(new Set(rows.map((r) => r.key)).size).toBe(4);
  });
  test('a row of steps keeps its key while it grows', () => {
    expect(rowsOf([step('b', 'x')])[0]!.key).toBe(rowsOf([step('b', 'x'), step('c', 'y')])[0]!.key);
  });
  test('no entries, no rows', () => expect(rowsOf([])).toEqual([]));
});

test('the line counts, then names', () => {
  expect(stepsLine([step('a', 'Read config.py')])).toBe('Read config.py');
  expect(stepsLine([step('a', 'Read a'), step('b', 'Ran: t'), step('c', 'Read c')])).toBe('3 steps: Read a, Ran: t, Read c');
});

test('what went wrong is counted apart: failed, refused, or both', () => {
  const [ok, running, failed, refused] = ['done', 'running', 'failed', 'refused'].map((state) => step(state, 'x', state));
  expect(troubleLine([ok!, running!])).toBe('');
  expect(troubleLine([refused!])).toBe('(1 refused)');
  expect(troubleLine([failed!, ok!, failed!])).toBe('(2 failed)');
  expect(troubleLine([refused!, failed!, running!])).toBe('(1 failed, 1 refused)');
});

test('the line names 20 steps at most, and still counts them all', () => {
  const steps = Array.from({ length: 21 }, (_, i) => step(`s${i}`, `Read ${i + 1}`));
  const names = steps.slice(0, 20).map((_, i) => `Read ${i + 1}`).join(', ');
  expect(stepsLine(steps.slice(0, 20))).toBe(`20 steps: ${names}`);
  expect(stepsLine(steps)).toBe(`21 steps: ${names}…`);
});

describe('start', () => {
  test('fills the list', () => {
    expect(emptyTalk).toEqual({ epoch: 0, available: false, entries: [], more: false, trimmed: false, loaded: false });
    expect(talkOf(say('x'))).toEqual({
      epoch: 2, available: true, entries: [say('x')], more: true, trimmed: false, loaded: true,
    });
  });
  test('replaces the whole list, also when the epoch is unchanged', () => {
    const talk = talkOf(say('a'), say('b'));
    expect(applyFrame(talk, start([say('c')], { more: false, trimmed: true }))).toEqual({
      epoch: 2, available: true, entries: [say('c')], more: false, trimmed: true, loaded: true,
    });
  });
  test('after a Stop the list is empty with epoch 0; one that cannot be read has an epoch', () => {
    const gone = { available: false, more: false };
    expect(applyFrame(talkOf(say('a')), start([], { ...gone, epoch: 0 }))).toEqual({
      epoch: 0, available: false, entries: [], more: false, trimmed: false, loaded: true,
    });
    expect(applyFrame(talkOf(say('a')), start([], { ...gone, epoch: 3 }))).toMatchObject({ epoch: 3, available: false, loaded: true });
  });
  test('an id that comes twice is there once', () => {
    expect(talkOf(say('a', 'old'), say('b'), say('a', 'new')).entries).toEqual([say('a', 'new'), say('b')]);
  });
});

describe('a start in the conversation that is held', () => {
  const held = talkOf(say('a'), say('b'), step('c', 'x', 'running'), say('d'));
  test('keeps what is older than its oldest entry, and replaces the rest', () => {
    const next = applyFrame(held, start([step('c', 'x'), say('d2'), say('e')], { trimmed: true }));
    expect(next.entries).toEqual([say('a'), say('b'), step('c', 'x'), say('d2'), say('e')]);
    expect(next).toMatchObject({ more: true, trimmed: false });
    expect(next.entries[0]).toBe(held.entries[0]);
  });
  test('more and trimmed stay as they were held', () => {
    const all = applyFrame(held, older('a', [say('z')], { more: false, trimmed: true }));
    expect(applyFrame(all, start([say('b')]))).toMatchObject({ more: false, trimmed: true });
    expect(ids(applyFrame(all, start([say('b')])))).toBe('z,a,b');
  });
  test('an entry that did not change is the same object, in a new list', () => {
    const next = applyFrame(held, start([say('b'), step('c', 'x'), say('d')]));
    expect(next).not.toBe(held);
    expect(next.entries[1]).toBe(held.entries[1]);
    expect(next.entries[2]).not.toBe(held.entries[2]);
    expect(applyFrame(held, start([say('b')]))).not.toBe(held);
  });
  test('an id is there once', () => {
    expect(ids(applyFrame(held, start([say('c'), say('a')].map((e) => ({ ...e }))))).split(',').sort()).toEqual(['a', 'b', 'c']);
  });
  test.each([
    ['another epoch', start([say('b')], { epoch: 3 })],
    ['no more', start([say('b')], { more: false })],
    ['unavailable', start([say('b')], { available: false })],
    ['a gap', start([say('x'), say('d')])],
    ['the same id at another time', start([{ ...say('b'), at: 7 }])],
    ['no entries', start([])],
  ])('replaces everything: %s', (_why, frame) => {
    expect(applyFrame(held, frame).entries).toEqual(frame.entries);
    expect(applyFrame(held, frame)).toMatchObject({ more: frame.more, trimmed: false, epoch: frame.epoch, available: frame.available });
  });
});

describe('put', () => {
  test('updates by id in place and appends the rest', () => {
    const talk = talkOf(say('a'), step('b', 'Ran: t', 'running'), say('c'));
    const next = applyFrame(talk, put([say('d'), step('b', 'Ran: t'), say('e')]));
    expect(next.entries).toEqual([say('a'), step('b', 'Ran: t'), say('c'), say('d'), say('e')]);
    expect(next.entries[0]).toBe(talk.entries[0]);
    expect(next.more).toBe(true);
    expect(ids(talk)).toBe('a,b,c'); // the list before is left alone
  });
  test('gives the same object when nothing changed', () => {
    const question = { id: 'q', kind: 'question', at: 1, text: 'Which?', answer: '' } as Entry;
    const talk = talkOf(say('a'), question, step('b', 'x'));
    expect(applyFrame(talk, put([{ ...say('a') }, { ...question }, { ...step('b', 'x') }]))).toBe(talk);
    expect(applyFrame(talk, put([]))).toBe(talk);
    expect(applyFrame(talk, put([{ ...question, answer: 'This' }]))).not.toBe(talk);
  });
  test('of another epoch, before any start or after a Stop, is dropped', () => {
    const talk = talkOf(say('a'));
    expect(applyFrame(talk, put([say('b')], { epoch: 1 }))).toBe(talk);
    expect(applyFrame(emptyTalk, put([say('b')], { epoch: 0 }))).toBe(emptyTalk);
    const stopped = applyFrame(talk, start([], { epoch: 0, available: false }));
    expect(applyFrame(stopped, put([say('b')], { epoch: 0 }))).toBe(stopped);
  });
});

describe('a put of an entry that is not held', () => {
  const at = (id: string, time: number, text = id) => ({ ...say(id, text), at: time }) as Entry;
  const talk = talkOf(at('e50', 50), at('e51', 51));
  test('that belongs to an older page waits for that page', () => {
    expect(applyFrame(talk, put([at('e20', 20, 'late')]))).toBe(talk);
    expect(ids(applyFrame(talk, put([at('e20', 20, 'late'), at('e52', 52)])))).toBe('e50,e51,e52');
    const full = applyFrame(talk, older('e50', [at('e19', 19), at('e20', 20, 'late'), at('e21', 21)]));
    expect(full.entries).toEqual([at('e19', 19), at('e20', 20, 'late'), at('e21', 21), at('e50', 50), at('e51', 51)]);
  });
  test('is appended when its time is unknown or not before the oldest, or when all is held', () => {
    expect(ids(applyFrame(talk, put([at('x', 0), at('y', 50)])))).toBe('e50,e51,x,y');
    expect(ids(applyFrame({ ...talk, more: false }, put([at('e20', 20)])))).toBe('e50,e51,e20');
  });
});

describe('older', () => {
  test('goes in front; an id also held moves to its place in the page and keeps its newer content', () => {
    const talk = talkOf(say('c'), say('d'));
    const next = applyFrame(talk, older('c', [say('a'), say('b'), say('a'), say('d', 'stale'), say('b')], { trimmed: true }));
    expect(next.entries).toEqual([say('a'), say('b'), say('d'), say('c')]);
    expect(next).toMatchObject({ more: false, trimmed: true });
  });
  test('an empty page still says that there is no more', () => {
    const talk = talkOf(say('c'));
    const next = applyFrame(talk, older('c', []));
    expect(next).toEqual({ ...talk, more: false });
    expect(applyFrame(next, older('c', []))).toBe(next);
  });
  test('a late older page of another epoch is dropped', () => {
    const talk = applyFrame(emptyTalk, { type: 'start', epoch: 2, available: true, entries: [say('x')], more: true, trimmed: false });
    expect(applyFrame(talk, { type: 'older', epoch: 1, entries: [say('old')], more: false, trimmed: false })).toBe(talk);
    expect(applyFrame(talk, older('x', [say('old')], { epoch: 1 }))).toBe(talk);
  });
  test('a late answer is dropped after a new start with the same epoch', () => {
    const talk = applyFrame(talkOf(say('c'), say('d')), start([say('x'), say('y')]));
    expect(applyFrame(talk, older('c', [say('a')]))).toBe(talk);
    expect(applyFrame(talkOf(), older(undefined, [say('a')]))).toEqual(talkOf());
  });
});

describe('odd frames', () => {
  const talk = talkOf(say('a'));
  test.each([
    null, undefined, 5, 'start', [], {}, [start([])], { type: 'other', epoch: 2, entries: [] },
    { type: 'step', epoch: 2, id: 'a', input: '', output: '' },
    start(null), start({}), start([], { epoch: '2' }), start([], { epoch: 1.5 }), start([], { epoch: -1 }),
    start([], { available: 1 }), start([], { more: 'yes' }), start([], { trimmed: null }),
    put(undefined), put('b'), put([null, 5, 'x', []]), older('a', 5), older('a', [], { more: 1 }),
  ])('%j changes nothing', (frame) => expect(applyFrame(talk, frame)).toBe(talk));

  test.each([
    { ...say('b'), kind: 'picture' }, { ...say('b'), kind: 'toString' }, { ...say('b'), kind: ['say'] },
    { ...say('b'), id: '' }, { ...say('b'), id: 7 }, { ...say('b'), id: 'x'.repeat(129) },
    { ...say('b'), at: '1' }, { ...say('b'), at: null }, { ...say('b'), at: Infinity }, { ...say('b'), text: 5 },
    { id: 'b', kind: 'question', at: 1, text: 'Which?' }, { id: 'b', kind: 'step', at: 1, text: 'b' },
    { ...step('b', 'x'), state: 'other' }, { ...step('b', 'x'), state: ['done'] }, { ...step('b', 'x'), title: {} },
  ])('the entry %j is left out, the others stay', (odd) => {
    expect(applyFrame(talk, put([odd]))).toBe(talk);
    expect(ids(applyFrame(talk, put([odd, say('c')])))).toBe('a,c');
    expect(ids(applyFrame(talk, start([odd, say('c')])))).toBe('c');
  });
  test('only the known fields are kept', () => {
    const next = applyFrame(talk, put([{ ...step('b', 'x'), input: 'ls', output: 'y', more: 1 }]));
    expect(next.entries[1]).toEqual(step('b', 'x'));
  });
});

test('a long conversation takes a put and its rows in linear time', () => {
  const many = (n: number) => Array.from({ length: n }, (_, i) => (i % 3 ? step(`s${i}`, 'Read x') : say(`s${i}`)));
  let reads = 0;
  const counted = (e: Entry) => new Proxy(e, { get: (t, k) => ((reads += 1), Reflect.get(t, k)) });
  const work = (n: number) => {
    const talk = { ...talkOf(), entries: many(n).map(counted) };
    reads = 0;
    rowsOf(applyFrame(talk, put(many(n + 10).slice(-100))).entries);
    return reads;
  };
  expect(work(8000)).toBeLessThan(work(2000) * 5);
});


describe('a question to answer', () => {
  const ask = { title: 'Which colour?', options: ['Red', 'Blue'] };
  const asking = { id: 'q', kind: 'say', at: 2, text: 'Which colour? Red or Blue', ask };
  const talkOf = (...entries: object[]) =>
    applyFrame(emptyTalk, { type: 'start', epoch: 1, available: true, entries, more: false, trimmed: false });

  it('is offered until the owner writes something', () => {
    expect(openAsk(talkOf(asking).entries)).toEqual({ id: 'q', ...ask });
    expect(openAsk(talkOf(asking, say('waiting for your choice')).entries)?.id).toBe('q');
    expect(openAsk(talkOf(asking, { id: 'o', kind: 'owner', at: 3, text: 'Red' }).entries)).toBeNull();
    expect(openAsk(talkOf(say('a')).entries)).toBeNull();
  });

  it('the newest one counts', () => {
    expect(openAsk(talkOf(asking, { ...asking, id: 'r' }).entries)?.id).toBe('r');
  });

  it('an odd one leaves the message as plain text', () => {
    for (const odd of [null, 'x', { title: 'x' }, { title: 'x', options: [] }, { title: 'x', options: [1] }, { title: '', options: ['a'] }]) {
      expect(talkOf({ ...asking, ask: odd }).entries).toEqual([{ id: 'q', kind: 'say', at: 2, text: asking.text }]);
    }
  });
});
