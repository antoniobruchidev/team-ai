import * as SecureStore from 'expo-secure-store';
import { getUnlock, setUnlock } from './unlockToken';
import { clearSession, loadSession, onSessionChange, saveSession } from './session';

jest.mock('expo-secure-store', () => {
  const store = new Map<string, string>();
  return {
    getItemAsync: jest.fn(async (k: string) => store.get(k) ?? null),
    setItemAsync: jest.fn(async (k: string, v: string) => void store.set(k, v)),
    deleteItemAsync: jest.fn(async (k: string) => void store.delete(k)),
  };
});

const s = { base: 'https://100.64.0.1:7443', token: 't', device: 'd' };

it('saves, loads and clears a session', async () => {
  expect(await loadSession()).toBeNull();
  await saveSession(s);
  expect(await loadSession()).toEqual(s);
  await clearSession();
  expect(await loadSession()).toBeNull();
});

it('reads secure storage once, then serves the cache', async () => {
  await saveSession(s);
  (SecureStore.getItemAsync as jest.Mock).mockClear();
  await loadSession();
  await loadSession();
  expect(SecureStore.getItemAsync).not.toHaveBeenCalled();
});

it('tells listeners when the session changes', async () => {
  const seen = jest.fn();
  const off = onSessionChange(seen);
  await saveSession(s);
  await clearSession();
  off();
  await saveSession(s);
  expect(seen).toHaveBeenCalledTimes(2);
});

it('treats a damaged stored value as no session', async () => {
  await jest.isolateModulesAsync(async () => {
    const store = require('expo-secure-store') as typeof SecureStore;
    const fresh = require('./session') as typeof import('./session');
    await store.setItemAsync('teamai.session', '{nope');
    expect(await fresh.loadSession()).toBeNull();
  });
});

describe('the shell unlock', () => {
  it('is dropped by sign-out', async () => {
    await saveSession(s);
    setUnlock('u');
    await clearSession();
    expect(getUnlock()).toBeNull();
  });
  it('is dropped when another server or token is saved, kept when the same is saved again', async () => {
    await saveSession(s);
    setUnlock('u');
    await saveSession({ ...s, device: 'other-device' });
    expect(getUnlock()).toBe('u');
    await saveSession({ ...s, base: 'https://192.168.1.10:7443' });
    expect(getUnlock()).toBeNull();
    setUnlock('u');
    await saveSession({ ...s, base: 'https://192.168.1.10:7443', token: 'new' });
    expect(getUnlock()).toBeNull();
  });
});
