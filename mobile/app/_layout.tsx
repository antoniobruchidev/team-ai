import { Stack } from 'expo-router';
import { StatusBar } from 'expo-status-bar';
import { useCallback, useEffect, useState } from 'react';
import { api } from '@/api';
import { gateOf, routeFor, type Gate } from '@/gate';
import { loadSession, onSessionChange, type Session } from '@/session';

type Auth = { session: Session | null; gate: Gate | null };

export default function RootLayout() {
  const [auth, setAuth] = useState<Auth | null>(null);

  const check = useCallback(async () => {
    const session = await loadSession();
    if (!session) return setAuth({ session: null, gate: null });
    try {
      await api('/api/workflows');
      setAuth({ session, gate: null });
    } catch (e) {
      setAuth({ session, gate: gateOf(e) });
    }
  }, []);

  useEffect(() => {
    void check();
    return onSessionChange(() => void check());
  }, [check]);

  const route = auth ? routeFor(auth.session, auth.gate) : null;
  return (
    <>
      <StatusBar style="light" />
      {route && (
        <Stack screenOptions={{ headerShown: false }}>
          <Stack.Protected guard={route === 'sign-in'}>
            <Stack.Screen name="sign-in" />
          </Stack.Protected>
          <Stack.Protected guard={route === 'waiting'}>
            <Stack.Screen name="waiting" />
          </Stack.Protected>
          <Stack.Protected guard={route === 'app'}>
            <Stack.Screen name="index" />
          </Stack.Protected>
        </Stack>
      )}
    </>
  );
}
