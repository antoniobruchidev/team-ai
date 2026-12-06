import { allowsNavigation, mustReset } from './webNavigation';

it('allows only the inline page itself', () => {
  expect(allowsNavigation('about:blank')).toBe(true);
});

it.each([
  'https://203.0.113.5/',
  'http://127.0.0.1:7440/',
  'about:blank#x',
  'about:blankx',
  'about:srcdoc',
  'javascript:alert(1)',
  'data:text/html,hi',
  'file:///etc/passwd',
  'intent://x',
  '',
])('refuses %p', (url) => {
  expect(allowsNavigation(url)).toBe(false);
});

describe('mustReset', () => {
  it('leaves the inline page alone', () => {
    expect(mustReset('about:blank')).toBe(false);
    expect(mustReset('')).toBe(false); // no URL yet: nothing has loaded
  });
  it.each(['https://203.0.113.5/', 'http://127.0.0.1:7440/', 'about:blank#x', 'about:srcdoc', 'data:text/html,hi', 'file:///etc/passwd', 'intent://x'])(
    'resets a web view that reached %p',
    (url) => {
      expect(mustReset(url)).toBe(true);
    },
  );
});
