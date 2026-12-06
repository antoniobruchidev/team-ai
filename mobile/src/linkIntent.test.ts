import { systemPath } from './linkIntent';

describe('systemPath', () => {
  it('opens the home screen when a link launched the app, whatever the link names', () => {
    expect(systemPath({ path: 'teamai://shell/abc?slug=super', initial: true })).toBe('/');
    expect(systemPath({ path: '/file/super/abc', initial: true })).toBe('/');
    expect(systemPath({ path: '/_sitemap', initial: true })).toBe('/');
  });
  it('drops a link that arrives while the app runs: the screen stays as it is', () => {
    expect(systemPath({ path: 'teamai://shell/abc?slug=super', initial: false })).toBeNull();
    expect(systemPath({ path: '/', initial: false })).toBeNull();
  });
});
