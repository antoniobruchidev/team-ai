import { answerOutcome, cardKind, detailsText, parseJsonAnswer, straightText, stripText, waitKey, type Wait } from './waits';

const wait = (over: Partial<Wait> = {}): Wait => ({
  run_id: 'r1',
  node_id: 'n1',
  iteration: null,
  since: 1,
  name: 'Ask',
  type: 'human_input',
  prompt: 'What now?',
  schema: { type: 'string' },
  display: null,
  ...over,
});

describe('cardKind', () => {
  it('is picker when the schema has x-choices', () => {
    const w = wait({ type: 'picker', schema: { type: 'string', enum: ['1'], 'x-choices': [{ id: '1', label: 'One', details: null }] } });
    expect(cardKind(w)).toBe('picker');
  });
  it('is display for a Display with an enum', () => {
    expect(cardKind(wait({ type: 'display', schema: { type: 'string', enum: ['keep', 'redo'] } }))).toBe('display');
  });
  it('is boolean, json and text by the schema type', () => {
    expect(cardKind(wait({ schema: { type: 'boolean' } }))).toBe('boolean');
    expect(cardKind(wait({ schema: { type: 'object' } }))).toBe('json');
    expect(cardKind(wait({ schema: { type: 'string' } }))).toBe('text');
  });
  it('is null for anything else', () => {
    expect(cardKind(wait({ schema: { type: 'number' } }))).toBeNull();
    expect(cardKind(wait({ schema: null }))).toBeNull();
    expect(cardKind(wait({ schema: { type: 'string', enum: ['a'] } }))).toBeNull();
  });
});

it('waitKey differs across iterations of one node', () => {
  expect(waitKey(wait({ iteration: 1 }))).not.toBe(waitKey(wait({ iteration: 2 })));
  expect(waitKey(wait())).toBe('r1:n1:');
});

it('parseJsonAnswer reads the curly quotes the iPhone keyboard types', () => {
  expect(parseJsonAnswer('{“a”:1}')).toEqual({ ok: true, value: { a: 1 } });
  expect(parseJsonAnswer('{“a”: “it’s”}')).toEqual({ ok: true, value: { a: 'it’s' } });
});

it('parseJsonAnswer keeps curly quotes inside valid JSON', () => {
  expect(parseJsonAnswer('{"a":"say “hi”"}')).toEqual({ ok: true, value: { a: 'say “hi”' } });
});

it('straightText undoes the iPhone keyboard smart punctuation', () => {
  expect(straightText('git commit —amend -m “it’s ‘ok’”')).toBe('git commit --amend -m "it\'s \'ok\'"');
  expect(straightText('ls -la')).toBe('ls -la');
});

it('parseJsonAnswer accepts JSON and refuses the rest', () => {
  expect(parseJsonAnswer('{"a":1}')).toEqual({ ok: true, value: { a: 1 } });
  expect(parseJsonAnswer('{a:1}')).toEqual({ ok: false, message: "That isn't valid JSON." });
  for (const t of ['[1]', 'null', '3', '"a"']) expect(parseJsonAnswer(t)).toEqual({ ok: false, message: "That isn't a JSON object." });
});

it('stripText names the kind and the node', () => {
  expect(stripText(wait({ type: 'picker', name: 'Pick a scene' }))).toBe('Picker waiting: Pick a scene');
});

it('answerOutcome maps the status', () => {
  expect(answerOutcome(202)).toBe('sent');
  expect(answerOutcome(409)).toBe('gone');
  expect(answerOutcome(404)).toBe('gone');
  expect(answerOutcome(500)).toBe('error');
});

it('detailsText keeps a string, compacts an object, and gives null for null', () => {
  expect(detailsText({ a: 1 })).toBe('{"a":1}');
  expect(detailsText('6 s · wide')).toBe('6 s · wide');
  expect(detailsText(null)).toBeNull();
});
