import { ApiError } from './api';
import { needsGate, reportFailure } from './authSignal';
import * as session from './session';

it('needs the gate for 401 and the two device 403s only', () => {
  expect(needsGate(new ApiError(401, null, 'x'))).toBe(true);
  expect(needsGate(new ApiError(403, 'device_pending', 'x'))).toBe(true);
  expect(needsGate(new ApiError(403, 'device_denied', 'x'))).toBe(true);
  expect(needsGate(new ApiError(403, 'shell_locked', 'x'))).toBe(false);
  expect(needsGate(new ApiError(500, null, 'x'))).toBe(false);
  expect(needsGate(new Error('network'))).toBe(false);
});

it('reportFailure asks the app to re-check the session, only for those failures', () => {
  const spy = jest.spyOn(session, 'recheckSession').mockImplementation(() => {});
  reportFailure(new Error('network'));
  expect(spy).not.toHaveBeenCalled();
  reportFailure(new ApiError(401, null, 'x'));
  expect(spy).toHaveBeenCalledTimes(1);
  spy.mockRestore();
});
