import { ApiError } from './api';
import { gateAfter, gateOf, routeFor, waitingStep, waitingText } from './gate';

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

describe('gateAfter', () => {
  const other = { base: 'https://192.168.1.10', token: 'u', device: 'd' };
  it('opens the gate when the check succeeds', () => {
    expect(gateAfter({ session: s, gate: 'pending' }, s, null)).toBeNull();
  });
  it('takes the gate a refusal names', () => {
    expect(gateAfter(null, s, new ApiError(403, 'device_pending', 'x'))).toBe('pending');
    expect(gateAfter({ session: s, gate: null }, s, new ApiError(401, null, 'x'))).toBe('signed-out');
  });
  it('keeps the gate it had for the same session when TeamAI cannot be reached', () => {
    for (const e of [new TypeError('Network request failed'), new ApiError(408, 'timeout', 'x'), new ApiError(502, null, 'x')]) {
      expect(gateAfter({ session: { ...s }, gate: 'pending' }, s, e)).toBe('pending');
      expect(gateAfter({ session: s, gate: 'denied' }, s, e)).toBe('denied');
      expect(gateAfter({ session: s, gate: null }, s, e)).toBeNull();
    }
  });
  it('lets a new session in when TeamAI cannot be reached: the app says so itself', () => {
    const e = new TypeError('Network request failed');
    expect(gateAfter(null, s, e)).toBeNull();
    expect(gateAfter({ session: null, gate: 'signed-out' }, s, e)).toBeNull();
    expect(gateAfter({ session: other, gate: 'pending' }, s, e)).toBeNull();
  });
});

describe('waitingStep', () => {
  it('leaves the waiting screen once the device is let in, or the token is refused', () => {
    expect(waitingStep({ ok: true })).toBe('leave');
    expect(waitingStep({ ok: false, error: new ApiError(401, null, 'x') })).toBe('leave');
  });
  it('shows pending or denied', () => {
    expect(waitingStep({ ok: false, error: new ApiError(403, 'device_pending', 'x') })).toBe('pending');
    expect(waitingStep({ ok: false, error: new ApiError(403, 'device_denied', 'x') })).toBe('denied');
  });
  it('stays on the waiting screen when TeamAI cannot be reached or fails', () => {
    for (const e of [new TypeError('Network request failed'), new ApiError(408, 'timeout', 'x'), new ApiError(500, null, 'x'), new ApiError(403, 'other', 'x')]) {
      expect(waitingStep({ ok: false, error: e })).toBe('stay');
    }
  });
});
