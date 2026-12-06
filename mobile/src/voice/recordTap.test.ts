import { tapTarget } from './recordTap';

describe('tapTarget', () => {
  const t = { kind: 'super' } as const;
  it('passes the current target when idle', () => {
    expect(tapTarget({ kind: 'idle', notice: null } as never, t)).toBe(t);
  });
  it('is none when idle without a target', () => {
    expect(tapTarget({ kind: 'idle', notice: null } as never, null)).toBeNull();
  });
  it('stops a recording whatever the target is now', () => {
    const rec = { kind: 'recording', target: { kind: 'operator', slug: 'a' }, startedAt: 1 } as const;
    expect(tapTarget(rec, null)).toBe(rec.target);
    expect(tapTarget(rec, t)).toBe(rec.target);
  });
});
