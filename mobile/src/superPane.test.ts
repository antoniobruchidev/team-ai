import { dogsLabel, dogsSwitch, errorLine, superView, voiceTarget } from './superPane';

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

describe('voiceTarget', () => {
  it('is the super-operator while the pane is open', () => {
    expect(voiceTarget({ superOpen: true, slug: 'a' })).toEqual({ kind: 'super' });
    expect(voiceTarget({ superOpen: true, slug: null })).toEqual({ kind: 'super' });
  });
  it('is the chosen workflow otherwise, or none', () => {
    expect(voiceTarget({ superOpen: false, slug: 'a' })).toEqual({ kind: 'operator', slug: 'a' });
    expect(voiceTarget({ superOpen: false, slug: null })).toBeNull();
  });
});

describe('errorLine', () => {
  it('maps locked to a sentence, passes other text, and is null without an error', () => {
    expect(errorLine('locked')).toBe('Unlock the shell to do this');
    expect(errorLine('boom')).toBe('boom');
    expect(errorLine(null)).toBeNull();
  });
});
