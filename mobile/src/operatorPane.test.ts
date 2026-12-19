import type { MenuChoice } from './menu';
import { choicesKey, keyRequest, paneState, reconnected, sameMenu, shownMenu } from './operatorPane';

describe('paneState', () => {
  it('asks to pick a workflow when there is none', () => {
    expect(paneState({ slug: null, loaded: true, running: true, error: null })).toBe('pick');
  });
  it('is loading until the first answer', () => {
    expect(paneState({ slug: 'a', loaded: false, running: false, error: null })).toBe('loading');
  });
  it('is stopped or running once loaded', () => {
    expect(paneState({ slug: 'a', loaded: true, running: false, error: 'x' })).toBe('stopped');
    expect(paneState({ slug: 'a', loaded: true, running: true, error: null })).toBe('running');
  });
});

describe('shownMenu', () => {
  const a = [{ key: '1', label: 'Yes' }, { key: '2', label: 'No' }];
  const base = { menu: a, hasMenus: true, running: true, answered: null as MenuChoice[] | null, unreachable: false };
  it('shows the menu while running with menus', () => {
    expect(shownMenu(base)).toBe(a);
  });
  it('shows nothing without menus, when stopped, or without a menu', () => {
    expect(shownMenu({ ...base, hasMenus: false })).toBeNull();
    expect(shownMenu({ ...base, running: false })).toBeNull();
    expect(shownMenu({ ...base, menu: null })).toBeNull();
  });
  it('hides the menu that was answered until the screen shows another', () => {
    expect(shownMenu({ ...base, answered: a })).toBeNull();
    const same = [{ key: '1', label: 'Yes' }, { key: '2', label: 'No' }];
    expect(shownMenu({ ...base, menu: same, answered: a })).toBeNull(); // same content
    expect(shownMenu({ ...base, menu: [{ key: '1', label: 'Other' }, { key: '2', label: 'No' }], answered: a })).not.toBeNull();
  });
  it('shows the menu again when the screen had no menu in between', () => {
    // the caller clears `answered` when the menu disappears
    expect(shownMenu({ ...base, answered: null })).toBe(a);
  });
});

describe('shownMenu while TeamAI cannot be reached', () => {
  const a = [{ key: '1', label: 'Yes' }];
  it('offers no menu: its buttons could answer whatever menu is live now', () => {
    expect(shownMenu({ menu: a, hasMenus: true, running: true, answered: null, unreachable: true })).toBeNull();
  });
});

describe('sameMenu', () => {
  it('compares menus by content', () => {
    expect(sameMenu([{ key: '1', label: 'Yes' }], [{ key: '1', label: 'Yes' }])).toBe(true);
    expect(sameMenu([{ key: '1', label: 'Yes' }], [{ key: '1', label: 'No' }])).toBe(false);
    expect(sameMenu(null, null)).toBe(true);
    expect(sameMenu(null, [{ key: '1', label: 'Yes' }])).toBe(false);
  });
});

describe('reconnected', () => {
  it('is true only when TeamAI can be reached again', () => {
    expect(reconnected(true, false)).toBe(true);
    expect(reconnected(false, false)).toBe(false);
    expect(reconnected(false, true)).toBe(false);
    expect(reconnected(true, true)).toBe(false);
  });
});

describe('keyRequest', () => {
  it("posts an Operator's key to its workflow, without the unlock", () => {
    expect(keyRequest({ kind: 'operator', slug: 'my flow' })).toEqual({ path: '/api/workflows/my%20flow/operator/key', unlock: false });
  });
  it("posts Super's key to Super, carrying the unlock", () => {
    expect(keyRequest({ kind: 'super' })).toEqual({ path: '/api/super/key', unlock: true });
  });
});

describe('choicesKey', () => {
  const a = [{ key: '1', label: 'Yes' }, { key: '2', label: 'No' }];
  it('changes with the menu, and with the question alone', () => {
    const key = choicesKey(a, 'First?');
    expect(choicesKey([...a], 'First?')).toBe(key);
    expect(choicesKey(a, 'Second?')).not.toBe(key);
    expect(choicesKey(a, null)).not.toBe(choicesKey(a, ''));
    expect(choicesKey([a[0]!], 'First?')).not.toBe(key);
  });
});
