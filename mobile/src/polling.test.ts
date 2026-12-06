import { AppState } from 'react-native';
import { startPolling } from './polling';

let listener: ((s: string) => void) | null = null;
const remove = jest.fn();

beforeEach(() => {
  jest.useFakeTimers();
  listener = null;
  remove.mockClear();
  (AppState as { currentState: string }).currentState = 'active';
  jest.spyOn(AppState, 'addEventListener').mockImplementation(((_: string, fn: (s: string) => void) => {
    listener = fn;
    return { remove };
  }) as never);
});
afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

it('runs at once and then every interval', () => {
  const tick = jest.fn();
  const stop = startPolling(tick, 1000);
  expect(tick).toHaveBeenCalledTimes(1);
  jest.advanceTimersByTime(3000);
  expect(tick).toHaveBeenCalledTimes(4);
  stop();
});

it('stops when the app goes to the background and fires once at once on return', () => {
  const tick = jest.fn();
  const stop = startPolling(tick, 1000);
  tick.mockClear();
  listener!('background');
  jest.advanceTimersByTime(10_000);
  expect(tick).not.toHaveBeenCalled();
  listener!('active');
  expect(tick).toHaveBeenCalledTimes(1);
  jest.advanceTimersByTime(2000);
  expect(tick).toHaveBeenCalledTimes(3);
  stop();
});

it('does not start a second timer when active is announced twice', () => {
  const tick = jest.fn();
  const stop = startPolling(tick, 1000);
  tick.mockClear();
  listener!('active');
  jest.advanceTimersByTime(1000);
  expect(tick).toHaveBeenCalledTimes(1);
  stop();
});

it('does not run while the app starts in the background', () => {
  (AppState as { currentState: string }).currentState = 'background';
  const tick = jest.fn();
  const stop = startPolling(tick, 1000);
  jest.advanceTimersByTime(5000);
  expect(tick).not.toHaveBeenCalled();
  listener!('active');
  expect(tick).toHaveBeenCalledTimes(1);
  stop();
});

it('stop clears the timer and the app-state subscription', () => {
  const tick = jest.fn();
  const stop = startPolling(tick, 1000);
  stop();
  tick.mockClear();
  jest.advanceTimersByTime(5000);
  expect(tick).not.toHaveBeenCalled();
  expect(remove).toHaveBeenCalledTimes(1);
  stop();
  expect(remove).toHaveBeenCalledTimes(1);
});
