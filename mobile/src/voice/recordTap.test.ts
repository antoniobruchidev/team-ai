import type { VoiceState } from './flow';
import { boxHint, pressRecord, reviewTarget } from './recordTap';

const sup = { kind: 'super' } as const;
const op = { kind: 'operator', slug: 'a' } as const;
const idle: VoiceState = { kind: 'idle', notice: null } as VoiceState;

describe('pressRecord', () => {
  it('taps the flow with the current target when idle', () => {
    const tap = jest.fn();
    pressRecord(idle, sup, tap);
    expect(tap).toHaveBeenCalledWith(sup);
  });
  it('does nothing when idle without a target', () => {
    const tap = jest.fn();
    pressRecord(idle, null, tap);
    expect(tap).not.toHaveBeenCalled();
  });
  it('stops a recording whatever the target is now', () => {
    const rec: VoiceState = { kind: 'recording', target: op, startedAt: 1 };
    for (const now of [null, sup]) {
      const tap = jest.fn();
      pressRecord(rec, now, tap);
      expect(tap).toHaveBeenCalledWith(op);
    }
  });
});

describe('reviewTarget', () => {
  it('is the captured target while a text is under review or being sent', () => {
    expect(reviewTarget({ kind: 'review', target: op, text: 'x' })).toBe(op);
    expect(reviewTarget({ kind: 'sending', target: sup, text: 'x' })).toBe(sup);
  });
  it('is none in every other state', () => {
    expect(reviewTarget(idle)).toBeNull();
    expect(reviewTarget({ kind: 'recording', target: op, startedAt: 1 })).toBeNull();
    expect(reviewTarget({ kind: 'transcribing', target: op })).toBeNull();
  });
});

it('boxHint says where a message goes, or why none can', () => {
  expect(boxHint(op, false)).toBe('Message the Operator');
  expect(boxHint(sup, true)).toBe('Message Super');
  expect(boxHint({ kind: 'answer', key: 'k', name: 'Ask', json: false }, false)).toBe('Your answer');
  expect(boxHint({ kind: 'answer', key: 'k', name: 'Ask', json: true }, false)).toBe('Your answer, as JSON: { }');
  expect(boxHint(null, true)).toBe('Super is not running');
  expect(boxHint(null, false)).toBe('Pick a workflow first');
});
