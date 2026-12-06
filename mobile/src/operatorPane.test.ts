import type { MenuChoice } from './menu';
import { paneState, shownMenu } from './operatorPane';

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
  const base = { menu: a, hasMenus: true, running: true, answered: null as MenuChoice[] | null };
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
