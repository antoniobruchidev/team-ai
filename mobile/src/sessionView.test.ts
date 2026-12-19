import { layerOf, moreBelow, nearTop, stillSince } from './sessionView';

describe('layerOf', () => {
  const base = { view: 'conversation', readiness: 'ready', late: false } as const;
  it('shows what the owner chose when the conversation can be shown', () => {
    expect(layerOf(base)).toEqual({ layer: 'conversation', unavailable: false, canSwitch: true });
    expect(layerOf({ ...base, view: 'terminal' })).toEqual({ layer: 'terminal', unavailable: false, canSwitch: true });
    expect(layerOf({ ...base, late: true }).layer).toBe('conversation');
  });
  it('shows the terminal and says so when it cannot', () => {
    for (const view of ['conversation', 'terminal'] as const) {
      expect(layerOf({ ...base, view, readiness: 'broken' })).toEqual({ layer: 'terminal', unavailable: true, canSwitch: false });
    }
  });
  it.each(['unknown', 'none'] as const)('%s: waits a moment, then the terminal, with nothing said to be wrong', (readiness) => {
    expect(layerOf({ ...base, readiness })).toEqual({ layer: 'conversation', unavailable: false, canSwitch: true });
    expect(layerOf({ ...base, readiness, late: true })).toEqual({ layer: 'terminal', unavailable: false, canSwitch: false });
  });
});

describe('nearTop', () => {
  it('is true within one screen of the oldest entry', () => {
    expect(nearTop({ offset: 0, viewport: 500, content: 300 })).toBe(true);
    expect(nearTop({ offset: 501, viewport: 500, content: 1500 })).toBe(true);
    expect(nearTop({ offset: 500, viewport: 500, content: 1500 })).toBe(false);
  });
  it('is false before anything was laid out', () => {
    expect(nearTop({ offset: 0, viewport: 0, content: 300 })).toBe(false);
    expect(nearTop({ offset: 0, viewport: 500, content: 0 })).toBe(false);
  });
});

describe('moreBelow', () => {
  it('is true until the end is reached', () => {
    expect(moreBelow({ offset: 0, viewport: 160, content: 400 })).toBe(true);
    expect(moreBelow({ offset: 240, viewport: 160, content: 400 })).toBe(false);
    expect(moreBelow({ offset: 0, viewport: 160, content: 160.4 })).toBe(false);
    expect(moreBelow({ offset: 0, viewport: 0, content: 400 })).toBe(false);
  });
});

describe('stillSince', () => {
  it('counts stillness from the last change, or from when the feed came back if that is later', () => {
    expect(stillSince(100, 50)).toBe(100);
    expect(stillSince(100, 900)).toBe(900);
  });
  it('stays 0 while no screen was seen', () => {
    expect(stillSince(0, 900)).toBe(0);
  });
});
