import { ApiError } from './api';
import { gateOf, routeFor, waitingText } from './gate';

const s = { base: 'https://100.64.0.1', token: 't', device: 'd' };

describe('gateOf', () => {
  it('maps the four cases', () => {
    expect(gateOf(new ApiError(401, null, 'no'))).toBe('signed-out');
    expect(gateOf(new ApiError(403, 'device_pending', 'no'))).toBe('pending');
    expect(gateOf(new ApiError(403, 'device_denied', 'no'))).toBe('denied');
  });
  it('is null for a 500, other 403s and non-API errors', () => {
    expect(gateOf(new ApiError(500, null, 'boom'))).toBeNull();
    expect(gateOf(new ApiError(403, 'bad token', 'no'))).toBeNull();
    expect(gateOf(new Error('offline'))).toBeNull();
    expect(gateOf(undefined)).toBeNull();
  });
});

describe('routeFor', () => {
  it('sends no session or a refused token to sign-in', () => {
    expect(routeFor(null, null)).toBe('sign-in');
    expect(routeFor(s, 'signed-out')).toBe('sign-in');
  });
  it('sends a pending or denied device to waiting', () => {
    expect(routeFor(s, 'pending')).toBe('waiting');
    expect(routeFor(s, 'denied')).toBe('waiting');
  });
  it('lets an allowed or unreachable session into the app', () => {
    expect(routeFor(s, null)).toBe('app');
  });
});

describe('waitingText', () => {
  it('names the state', () => {
    expect(waitingText('pending')).toMatch(/Allow/);
    expect(waitingText('denied')).toMatch(/denied/i);
  });
});
