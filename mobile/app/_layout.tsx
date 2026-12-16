import { Stack, usePathname } from 'expo-router';
import { StatusBar } from 'expo-status-bar';
import { useCallback, useEffect, useState } from 'react';
import { Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { api } from '@/api';
import { gateAfter, routeFor, type Gate } from '@/gate';
import { latest } from '@/latest';
import { usePush } from '@/usePush';
import { UnlockSheet } from '@/UnlockSheet';
import { resetStores } from '@/stores/reset';
import { useWaitsPoll } from '@/stores/waits';
import { WaitStrip } from '@/WaitStrip';
import { loadSession, onSessionChange, type Session } from '@/session';
import { colors } from '@/theme';

const probe = latest();

type Auth = { session: Session | null; gate: Gate | null };

export default function RootLayout() {
  const [auth, setAuth] = useState<Auth | null>(null);

  const check = useCallback(async () => {
    const current = probe();
    const session = await loadSession();
    if (!current()) return;
    if (!session) return setAuth({ session: null, gate: null });
    let error: unknown | null = null;
    try {
      await api('/api/workflows');
    } catch (e) {
      error = e;
    }
    // A network failure keeps the gate it had: a waiting device is not let into the app by it.
    if (current()) setAuth((previous) => ({ session, gate: gateAfter(previous, session, error) }));
  }, []);

  useEffect(() => {
    void check();
    return onSessionChange(() => void check());
  }, [check]);

  const route = auth ? routeFor(auth.session, auth.gate) : null;
  const pathname = usePathname();
  const insets = useSafeAreaInsets();
  useWaitsPoll(route === 'app');
  usePush(route === 'app');
  // The main screen has its own strip and the card; sign-in and waiting are not app screens.
  const strip = route === 'app' && pathname !== '/' && pathname !== '/sign-in' && pathname !== '/waiting';

  // Leaving the app screens (signed out, waiting, denied) ends all polling and forgets the server's state.
  useEffect(() => {
    if (route && route !== 'app') void resetStores();
  }, [route]);
  return (
    <>
      <StatusBar style="light" />
      {!route && (
        <View style={{ flex: 1, backgroundColor: colors.bg, alignItems: 'center', justifyContent: 'center' }}>
          <Text style={{ color: colors.muted, fontSize: 16 }}>Connecting…</Text>
        </View>
      )}
      {route && (
        <View style={{ flex: 1, backgroundColor: colors.bg }}>
          <Stack screenOptions={{ headerShown: false }}>
            <Stack.Protected guard={route === 'sign-in'}>
              <Stack.Screen name="sign-in" />
            </Stack.Protected>
            <Stack.Protected guard={route === 'waiting'}>
              <Stack.Screen name="waiting" />
            </Stack.Protected>
            <Stack.Protected guard={route === 'app'}>
              <Stack.Screen name="index" />
              <Stack.Screen name="proposals" />
              <Stack.Screen name="tickets" />
              <Stack.Screen name="files" />
              <Stack.Screen name="file/[slug]/[id]" />
              <Stack.Screen name="shell/[id]" />
              <Stack.Screen name="settings" />
            </Stack.Protected>
          </Stack>
          {strip && <WaitStrip main={false} bottomInset={insets.bottom} />}
        </View>
      )}
      {route === 'app' && <UnlockSheet />}
    </>
  );
}
