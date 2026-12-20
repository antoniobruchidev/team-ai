import { createOutbox, parsePageMessage } from './terminalBridge';

function harness() {
  const scripts: string[] = [];
  let pending: (() => void) | null = null;
  const cancel = jest.fn();
  const out = createOutbox((s) => scripts.push(s), {
    request: (cb) => {
      pending = cb;
      return 7;
    },
    cancel,
  });
  const frame = () => {
    const cb = pending;
    pending = null;
    cb?.();
  };
  // Runs the script against a fake page and returns the messages it delivered.
  const delivered = (script: string) => {
    const got: unknown[] = [];
    new Function('window', script)({ __teamaiTerminal: (m: unknown) => got.push(m) });
    return got;
  };
  return { out, scripts, frame, cancel, delivered, isPending: () => pending !== null };
}

it('delivers reset, size and merged data in order in one script per frame', () => {
  const h = harness();
  h.out.push({ type: 'reset', turn: 1 });
  h.out.push({ type: 'size', cols: 120, rows: 40 });
  h.out.push(Uint8Array.of(104, 105));
  h.out.push(Uint8Array.of(33));
  expect(h.scripts).toEqual([]);
  h.frame();
  expect(h.scripts).toHaveLength(1);
  expect(h.delivered(h.scripts[0])).toEqual([
    { type: 'reset', turn: 1 },
    { type: 'size', cols: 120, rows: 40 },
    { type: 'data', data: 'aGkh' }, // "hi!"
  ]);
});

it('keeps byte runs apart when a message sits between them', () => {
  const h = harness();
  h.out.push(Uint8Array.of(97));
  h.out.push({ type: 'reset', turn: 1 });
  h.out.push(Uint8Array.of(98));
  h.frame();
  expect(h.delivered(h.scripts[0])).toEqual([
    { type: 'data', data: 'YQ==' },
    { type: 'reset', turn: 1 },
    { type: 'data', data: 'Yg==' },
  ]);
});

it('asks for one frame at a time and a new one after a flush', () => {
  const h = harness();
  h.out.push(Uint8Array.of(1));
  h.frame();
  expect(h.isPending()).toBe(false);
  h.out.push(Uint8Array.of(2));
  expect(h.isPending()).toBe(true);
  h.frame();
  expect(h.scripts).toHaveLength(2);
});

it('dispose drops the queue and cancels the frame', () => {
  const h = harness();
  h.out.push(Uint8Array.of(1));
  h.out.push({ type: 'reset', turn: 1 });
  h.out.dispose();
  expect(h.cancel).toHaveBeenCalledWith(7);
  h.frame();
  expect(h.scripts).toEqual([]);
});

it('does nothing on a page that has not defined its entry point', () => {
  const h = harness();
  h.out.push({ type: 'reset', turn: 1 });
  h.frame();
  expect(() => new Function('window', h.scripts[0])({})).not.toThrow();
});

describe('parsePageMessage', () => {
  it('accepts ready and screen', () => {
    expect(parsePageMessage('{"type":"ready"}')).toEqual({ type: 'ready' });
    expect(parsePageMessage('{"type":"screen","turn":2,"lines":["a",""]}')).toEqual({ type: 'screen', turn: 2, lines: ['a', ''] });
  });

  it('takes the wrapped rows along, when the page tells them', () => {
    expect(parsePageMessage('{"type":"screen","turn":2,"lines":["a","b"],"wrapped":[1]}')).toEqual({ type: 'screen', turn: 2, lines: ['a', 'b'], wrapped: [1] });
  });

  it.each([
    'not json',
    'null',
    '[]',
    '"ready"',
    '{}',
    '{"type":"other"}',
    '{"type":"screen"}',
    '{"type":"screen","turn":2}',
    '{"type":"screen","lines":["a"]}',
    '{"type":"screen","turn":"2","lines":["a"]}',
    '{"type":"screen","turn":2,"lines":"a"}',
    '{"type":"screen","turn":2,"lines":[1]}',
    '{"type":"screen","turn":2,"lines":["a"],"wrapped":1}',
    '{"type":"screen","turn":2,"lines":["a"],"wrapped":["0"]}',
  ])('ignores %p', (data) => {
    expect(parsePageMessage(data)).toBeNull();
  });
});
