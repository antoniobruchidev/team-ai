import { answerTarget, dogsLabel, dogsSwitch, errorLine, paneBody, staleLock, superView, voiceTarget } from './superPane';

describe('superView', () => {
  it('is closed when the pane is closed, whatever the state', () => {
    expect(superView({ open: false, state: 'running', held: true })).toBe('closed');
  });
  it('is stopped when the super-operator is stopped, held or not', () => {
    expect(superView({ open: true, state: 'stopped', held: false })).toBe('stopped');
    expect(superView({ open: true, state: 'stopped', held: true })).toBe('stopped');
  });
  it('is locked while running without an unlock', () => {
    expect(superView({ open: true, state: 'running', held: false })).toBe('locked');
  });
  it('is the terminal while running with an unlock', () => {
    expect(superView({ open: true, state: 'running', held: true })).toBe('terminal');
  });
});

describe('dogsLabel', () => {
  it('names the two positions', () => {
    expect(dogsLabel(true)).toBe('Dogs out');
    expect(dogsLabel(false)).toBe('Dogs in');
  });
});

describe('dogsSwitch', () => {
  it('follows the server when nothing blocks it', () => {
    expect(dogsSwitch({ dogs: true, dogsBlocked: null })).toEqual({ value: true, disabled: false, reason: null });
    expect(dogsSwitch({ dogs: false, dogsBlocked: null })).toEqual({ value: false, disabled: false, reason: null });
  });
  it('is disabled with the reason when the dogs cannot be let out', () => {
    expect(dogsSwitch({ dogs: false, dogsBlocked: 'No super-operator is running' })).toEqual({
      value: false,
      disabled: true,
      reason: 'No super-operator is running',
    });
  });
  it('can always bring the dogs in', () => {
    expect(dogsSwitch({ dogs: true, dogsBlocked: 'x' })).toEqual({ value: true, disabled: false, reason: null });
  });
});

const ask = { kind: 'answer', key: 'k', name: 'Ask', json: false } as const;

it('answerTarget is the card\'s node for a text or JSON answer only, and not while it is aside', () => {
  const wait = (schema: object) => ({ run_id: 'r', node_id: 'n', name: 'Ask', type: 'human_input', prompt: '', schema, iteration: null, since: 1 }) as never;
  expect(answerTarget(wait({ type: 'string' }), false)).toMatchObject({ kind: 'answer', name: 'Ask', json: false });
  expect(answerTarget(wait({ type: 'object' }), false)).toMatchObject({ json: true });
  expect(answerTarget(wait({ type: 'boolean' }), false)).toBeNull();
  expect(answerTarget(wait({ type: 'string' }), true)).toBeNull();
  expect(answerTarget(null, false)).toBeNull();
});

describe('voiceTarget', () => {
  it('types into the card while a text or json wait is up, whatever else is open', () => {
    expect(voiceTarget({ superOpen: true, running: true, slug: 'wf', answering: ask })).toEqual(ask);
    expect(voiceTarget({ superOpen: false, running: false, slug: null, answering: ask })).toEqual(ask);
  });
  it('is the super-operator while the pane is open and it runs', () => {
    expect(voiceTarget({ superOpen: true, running: true, slug: 'a', answering: null })).toEqual({ kind: 'super' });
    expect(voiceTarget({ superOpen: true, running: true, slug: null, answering: null })).toEqual({ kind: 'super' });
  });
  it('is none while the pane is open and the super-operator is stopped', () => {
    expect(voiceTarget({ superOpen: true, running: false, slug: 'a', answering: null })).toBeNull();
  });
  it('is the chosen workflow otherwise, or none, whether or not the super-operator runs', () => {
    expect(voiceTarget({ superOpen: false, running: false, slug: 'a', answering: null })).toEqual({ kind: 'operator', slug: 'a' });
    expect(voiceTarget({ superOpen: false, running: true, slug: null, answering: null })).toBeNull();
  });
});

describe('paneBody', () => {
  it('loads first, then follows the view', () => {
    expect(paneBody({ view: 'terminal', loaded: false, closed: null })).toBe('loading');
    expect(paneBody({ view: 'stopped', loaded: true, closed: null })).toBe('stopped');
    expect(paneBody({ view: 'locked', loaded: true, closed: null })).toBe('unlock');
    expect(paneBody({ view: 'terminal', loaded: true, closed: null })).toBe('terminal');
  });
  it('refuses a device that may not watch, and asks to unlock after a lapse', () => {
    expect(paneBody({ view: 'terminal', loaded: true, closed: 4403 })).toBe('denied');
    expect(paneBody({ view: 'terminal', loaded: true, closed: 4423 })).toBe('unlock');
  });
  it('a stopped super-operator shows stopped whatever closed says', () => {
    expect(paneBody({ view: 'stopped', loaded: true, closed: 4403 })).toBe('stopped');
  });
});

describe('staleLock', () => {
  it('is true when an unlock came back after the lapse', () => {
    expect(staleLock({ closed: 4423, held: true })).toBe(true);
  });
  it('is false while still locked or for another close', () => {
    expect(staleLock({ closed: 4423, held: false })).toBe(false);
    expect(staleLock({ closed: 4403, held: true })).toBe(false);
    expect(staleLock({ closed: null, held: true })).toBe(false);
  });
});

describe('errorLine', () => {
  it('maps locked to a sentence, passes other text, and is null without an error', () => {
    expect(errorLine('locked')).toBe('Unlock the shell to do this');
    expect(errorLine('boom')).toBe('boom');
    expect(errorLine(null)).toBeNull();
  });
});
