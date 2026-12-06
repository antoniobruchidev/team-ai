import { useEffect, useState } from 'react';
import { Pressable, Text, View } from 'react-native';
import { api } from '@/api';
import { waitingStep, waitingText } from '@/gate';
import { startPolling } from '@/polling';
import { clearSession, recheckSession } from '@/session';
import { colors } from '@/theme';

const POLL_MS = 3000;

export default function Waiting() {
  const [state, setState] = useState<'pending' | 'denied'>('pending');
  // Bumped by Check again: one more look after a denial.
  const [round, setRound] = useState(0);

  // Looks at once and then every 3 s while pending, not in the background and never two at a time.
  // A denial stops looking until Check again; a network failure keeps this screen as it is.
  useEffect(() => {
    if (state === 'denied' && round === 0) return;
    let live = true;
    let inFlight = false;
    const look = async () => {
      if (inFlight) return;
      inFlight = true;
      let step: ReturnType<typeof waitingStep>;
      try {
        await api('/api/workflows');
        step = waitingStep({ ok: true });
      } catch (e) {
        step = waitingStep({ ok: false, error: e });
      } finally {
        inFlight = false;
      }
      if (!live) return;
      if (step === 'leave') recheckSession();
      else if (step === 'pending' || step === 'denied') {
        setRound(0);
        setState(step);
      }
    };
    const stop = startPolling(() => void look(), POLL_MS);
    return () => {
      live = false;
      stop();
    };
  }, [state, round]);

  return (
    <View style={{ flex: 1, backgroundColor: colors.bg, alignItems: 'center', justifyContent: 'center', padding: 24 }}>
      <Text style={{ color: colors.text, fontSize: 22, fontWeight: '600' }}>Waiting for the owner</Text>
      <Text style={{ color: colors.muted, marginTop: 12, textAlign: 'center' }}>{waitingText(state)}</Text>
      {state === 'denied' && (
        <Pressable accessibilityRole="button" onPress={() => setRound((n) => n + 1)} style={{ marginTop: 24, padding: 12 }}>
          <Text style={{ color: colors.accent, fontSize: 16 }}>Check again</Text>
        </Pressable>
      )}
      <Pressable accessibilityRole="button" onPress={() => void clearSession()} style={{ marginTop: state === 'denied' ? 8 : 32, padding: 12 }}>
        <Text style={{ color: colors.accent, fontSize: 16 }}>Sign out</Text>
      </Pressable>
    </View>
  );
}
