import { Ionicons } from '@expo/vector-icons';
import { useFocusEffect } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { ActivityIndicator, AppState, Pressable, StyleSheet, Text, View } from 'react-native';
import { colors } from '@/theme';
import type { Target, VoiceState } from './flow';
import { useClipRecorder } from './recorder';
import { pressRecord } from './recordTap';
import { bindRecorder, useVoice, voice } from './voice';

const RED = '#d33';

const clock = (ms: number) => {
  const secs = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, '0')}`;
};

function useElapsed(state: VoiceState): number {
  const [now, setNow] = useState(() => Date.now());
  const recording = state.kind === 'recording';
  useEffect(() => {
    if (!recording) return;
    setNow(Date.now());
    const id = setInterval(() => setNow(Date.now()), 250);
    return () => clearInterval(id);
  }, [recording]);
  return state.kind === 'recording' ? now - state.startedAt : 0;
}

/** The red record button: tap to record, tap to stop. `target` is where the text will go (captured at
 * the first tap); null disables it, but a recording can always be stopped. */
export function RecordButton({ target }: { target: Target | null }) {
  const state = useVoice();
  const recorder = useClipRecorder();
  const elapsed = useElapsed(state);

  // Unmounting (sign-out) drops whatever is going on, before the recorder goes away.
  useEffect(() => {
    const unbind = bindRecorder(recorder);
    return () => {
      voice.reset();
      unbind();
    };
  }, [recorder]);

  // Leaving the screen or the app throws a recording away.
  useFocusEffect(useCallback(() => () => voice.leave(), []));
  useEffect(() => {
    const sub = AppState.addEventListener('change', (s) => {
      if (s === 'background') voice.leave();
    });
    return () => sub.remove();
  }, []);

  const busy = state.kind === 'transcribing' || state.kind === 'sending';
  const recording = state.kind === 'recording';
  const canStart = (state.kind === 'idle' || state.kind === 'error') && target !== null;
  const enabled = recording || canStart;

  let line: { text: string; error?: boolean } | null = null;
  if (recording) line = { text: clock(elapsed) };
  else if (state.kind === 'idle' && state.notice) line = { text: state.notice };
  else if (state.kind === 'error') line = { text: state.message, error: true };

  return (
    <View style={styles.wrap}>
      <Pressable
        accessibilityRole="button"
        accessibilityLabel={recording ? 'Stop recording' : busy ? 'Working' : 'Record'}
        accessibilityState={{ disabled: !enabled, busy }}
        disabled={!enabled}
        onPress={() => pressRecord(state, target, voice.tap)}
        style={[styles.button, !enabled && !busy && styles.dim]}
      >
        {busy ? (
          <ActivityIndicator color="#fff" />
        ) : recording ? (
          <View style={styles.stop} />
        ) : (
          <Ionicons name="mic" size={30} color="#fff" />
        )}
      </Pressable>
      {line?.error ? (
        // An error line is dismissed by a tap (it also goes by itself after a few seconds).
        <Pressable accessibilityRole="button" accessibilityHint="Dismisses the message" onPress={() => voice.dismiss()}>
          <Text numberOfLines={2} style={[styles.line, styles.error]}>
            {line.text}
          </Text>
        </Pressable>
      ) : (
        line && (
          <Text numberOfLines={2} style={styles.line}>
            {line.text}
          </Text>
        )
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  wrap: { alignItems: 'center', justifyContent: 'center', gap: 4, paddingHorizontal: 16 },
  button: { width: 64, height: 64, borderRadius: 32, backgroundColor: RED, alignItems: 'center', justifyContent: 'center' },
  dim: { opacity: 0.5 },
  stop: { width: 22, height: 22, borderRadius: 3, backgroundColor: '#fff' },
  line: { color: colors.muted, fontSize: 13, textAlign: 'center' },
  error: { color: colors.danger },
});
