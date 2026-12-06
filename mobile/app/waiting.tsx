import { useEffect, useState } from 'react';
import { Pressable, Text, View } from 'react-native';
import { api } from '@/api';
import { gateOf, waitingText } from '@/gate';
import { clearSession, recheckSession } from '@/session';
import { colors } from '@/theme';

const POLL_MS = 3000;

export default function Waiting() {
  const [state, setState] = useState<'pending' | 'denied'>('pending');

  useEffect(() => {
    let live = true;
    const poll = async () => {
      try {
        await api('/api/workflows');
        if (live) recheckSession();
      } catch (e) {
        const gate = gateOf(e);
        if (!live) return;
        if (gate === 'pending' || gate === 'denied') setState(gate);
        else recheckSession();
      }
    };
    const timer = setInterval(() => void poll(), POLL_MS);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, []);

  return (
    <View style={{ flex: 1, backgroundColor: colors.bg, alignItems: 'center', justifyContent: 'center', padding: 24 }}>
      <Text style={{ color: colors.text, fontSize: 22, fontWeight: '600' }}>Waiting for the owner</Text>
      <Text style={{ color: colors.muted, marginTop: 12, textAlign: 'center' }}>{waitingText(state)}</Text>
      <Pressable onPress={() => void clearSession()} style={{ marginTop: 32, padding: 12 }}>
        <Text style={{ color: colors.accent, fontSize: 16 }}>Sign out</Text>
      </Pressable>
    </View>
  );
}
