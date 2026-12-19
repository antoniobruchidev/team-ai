import { followAfter, followStart, layerOf, leastHeight, moreBelow, nearTop, stillSince, type Following, type ListEvent } from './sessionView';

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

describe('followAfter', () => {
  // A list of 3000 points at its newest entry, at rest. `at` is in ms.
  const rest = { ...followStart, scrolledHeight: 3000, contentHeight: 3000 };
  const scroll = (offset: number, at: number, height = 3000, byHand = false): ListEvent => ({ type: 'scroll', offset, height, byHand, at });
  const grow = (height: number, at: number, byHand = false): ListEvent => ({ type: 'content', height, viewport: 500, byHand, at });
  /** What each event leads to: whether the list follows, and whether it is sent to the newest entry. */
  const run = (from: Following, ...events: ListEvent[]) => {
    let f = from;
    return events.map((e) => {
      f = followAfter(f, e);
      return [f.on, f.toLatest];
    });
  };
  const reading: Following = { ...rest, on: false };

  it('a fling that ends at the newest entry resumes, also when its last scroll event was lost', () => {
    expect(run(reading, scroll(400, 1000, 3000, true), scroll(90, 1100, 3000, true), scroll(0, 1200, 3000, true))).toEqual([
      [false, false], [false, false], [true, false],
    ]);
  });
  it('whatever event says the list is at its newest entry resumes', () => {
    expect(run(reading, scroll(0.4, 1000))).toEqual([[true, false]]);
    expect(run(reading, scroll(0, 1000, 3300))).toEqual([[true, false]]);
  });
  it('a scroll without a finger and without growth is the owner reading further up, and is not undone', () => {
    expect(run(rest, scroll(400, 1000), scroll(800, 1100), grow(3300, 1200))).toEqual([[false, false], [false, false], [false, false]]);
    expect(run(rest, scroll(40, 1000))).toEqual([[true, false]]);
  });
  it('also when it is the first scroll since the list was filled, or since older rows were drawn', () => {
    expect(run({ ...followStart, contentHeight: 3000 }, scroll(400, 5000))).toEqual([[false, false]]);
    expect(run(rest, grow(3600, 1000), scroll(400, 5000, 3600))).toEqual([[true, true], [false, false]]);
  });
  it('a burst of three entries is followed when the scroll events come first', () => {
    const out = run(
      rest,
      scroll(300, 1000, 3300), grow(3300, 1001), scroll(0, 1010, 3300),
      scroll(300, 1050, 3600), grow(3600, 1051),
      scroll(600, 1080, 3900), grow(3900, 1081), scroll(0, 1100, 3900),
    );
    expect(out.every(([on]) => on)).toBe(true);
    expect(out.map(([, toLatest]) => toLatest)).toEqual([true, true, false, true, true, true, true, false]);
  });
  it('and when they come after, twice, or not at all', () => {
    const out = run(
      rest,
      grow(3300, 1000), scroll(0, 1005, 3300), scroll(300, 1006, 3300),
      grow(3600, 1050),
      grow(3900, 1100), scroll(900, 1105, 3900),
    );
    expect(out.every(([on]) => on)).toBe(true);
    // The last one moved the list after it was sent back: it is sent back again.
    expect(out.map(([, toLatest]) => toLatest)).toEqual([true, false, false, true, true, true]);
  });
  it('a late scroll event that first tells the new height is still the growth', () => {
    expect(run(rest, grow(3300, 1000), scroll(300, 2000, 3300))).toEqual([[true, true], [true, true]]);
  });
  // Android can run the scroll to the newest entry before the growth that asked for it is drawn: it does
  // nothing, and the list then moves up to keep its place.
  it.each([1, 3])('a list moved after it was sent back (growths: %d) ends at the newest entry, asked once for each', (growths) => {
    let f = rest;
    let asked = 0;
    const tell = (e: ListEvent) => {
      f = followAfter(f, e);
      if (f.toLatest) asked += 1;
      return f.toLatest;
    };
    let at = 1000;
    for (let i = 1; i <= growths; i++) expect(tell(grow(3000 + 300 * i, (at += 5)))).toBe(true); // too early
    asked = 0;
    for (let i = 1; i <= growths; i++) {
      const height = 3000 + 300 * i;
      expect(tell(scroll(300, (at += 5), height))).toBe(true);
      expect(tell(scroll(0, (at += 5), height))).toBe(false); // the answer asks for nothing more
    }
    expect(asked).toBe(growths);
    expect(f).toMatchObject({ on: true, toLatest: false });
  });
  it('a scroll to the newest entry that changes nothing is not asked for over and over', () => {
    expect(run(rest, grow(3300, 1000), scroll(300, 1005, 3300), scroll(300, 1010, 3300), scroll(300, 1015, 3300))).toEqual([
      [true, true], [true, true], [true, false], [true, false],
    ]);
  });
  it('a hand on the list is not overruled by a late move', () => {
    expect(run(rest, scroll(40, 1000, 3300, true))).toEqual([[true, false]]);
  });
  it('the owner can scroll up again once the list has settled', () => {
    expect(run(rest, grow(3300, 1000), scroll(300, 1005, 3300), scroll(700, 1400, 3300)).at(-1)).toEqual([false, false]);
  });
  it('growth while away changes nothing', () => {
    expect(run(reading, scroll(1200, 1000, 3300), grow(3300, 1001), grow(3600, 1500), scroll(1500, 1505, 3600))).toEqual([
      [false, false], [false, false], [false, false], [false, false],
    ]);
  });
  it('a drag that ends close to the newest entry goes on following, with the next growth', () => {
    expect(run(rest, scroll(50, 1000, 3000, true), scroll(45, 1100, 3000, true), grow(3300, 1500))).toEqual([
      [true, false], [true, false], [true, true],
    ]);
  });
  it('nothing is moved under the finger', () => {
    expect(run(rest, grow(3300, 1000, true))).toEqual([[true, false]]);
  });
  it('growth only: a closed row, or the same height again, moves nothing', () => {
    expect(run(rest, grow(2800, 1000), grow(2800, 1001))).toEqual([[true, false], [true, false]]);
  });
  it('a list that fits on the screen follows, and so does one sent to the latest, whatever scroll event was on its way', () => {
    expect(run(reading, grow(400, 1000))[0]![0]).toBe(true);
    expect(run(reading, { type: 'latest', at: 1000 }, scroll(1200, 1010))).toEqual([[true, true], [true, false]]);
  });
});

describe('leastHeight', () => {
  it('is what must stay visible, or all of it when that is less, and room for the arrow when there is more', () => {
    expect(leastHeight({ offset: 0, viewport: 160, content: 400 }, 60)).toBe(78);
    expect(leastHeight({ offset: 0, viewport: 160, content: 20 }, 60)).toBe(20);
  });
});
