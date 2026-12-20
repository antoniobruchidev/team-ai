import { Ionicons } from '@expo/vector-icons';
import { useFocusEffect } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { ActivityIndicator, AppState, Keyboard, Pressable, StyleSheet, Text, TextInput, View } from 'react-native';
import { useWorkflows } from '@/stores/workflows';
import { MONO } from '@/mono';
import { colors } from '@/theme';
import type { Target, VoiceState } from './flow';
import { useClipRecorder } from './recorder';
import { boxHint, pressRecord, reviewTarget } from './recordTap';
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

function useTargetName(target: Target | null): string {
  const list = useWorkflows((s) => s.list);
  if (!target) return '';
  if (target.kind === 'super') return 'Super';
  if (target.kind === 'answer') return target.name;
  return list.find((w) => w.slug === target.slug)?.name ?? target.slug;
}

/** The message box under the panes. Empty, it holds the record button on its right; with text in it, typed
 * or heard, Discard over Send take its place. `target` is where a new message goes (captured at the first
 * character or the record tap): the Operator, Super or the waiting Human input; null disables it, but a recording can always be stopped. */
export function Composer({ target, superOpen }: { target: Target | null; superOpen: boolean }) {
  const state = useVoice();
  const recorder = useClipRecorder();
  const elapsed = useElapsed(state);
  const draftFor = useTargetName(reviewTarget(state));
  const to = reviewTarget(state) ?? target;
  const json = to?.kind === 'answer' && to.json;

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

  const recording = state.kind === 'recording';
  const sending = state.kind === 'sending';
  const drafting = state.kind === 'review' || sending;
  const text = drafting ? state.text : '';
  const free = state.kind === 'idle' || state.kind === 'error';
  const editable = state.kind === 'review' || (free && target !== null);
  const canSend = state.kind === 'review' && text.trim() !== '';
  const canRecord = recording || (free && target !== null);

  const hint = recording ? `Recording ${clock(elapsed)}` : state.kind === 'transcribing' ? 'Turning it into text…' : boxHint(target, superOpen);
  const error = state.kind === 'error' ? state.message : state.kind === 'review' ? state.error : undefined;
  const line = drafting ? `To ${draftFor}` : state.kind === 'idle' ? state.notice : null;

  return (
    <View style={styles.wrap}>
      {!!line && (
        <Text numberOfLines={2} style={styles.line}>
          {line}
        </Text>
      )}
      {!!error && (
        <Pressable accessibilityRole="button" accessibilityHint="Dismisses the message" onPress={() => voice.dismiss()}>
          <Text numberOfLines={3} style={[styles.line, styles.error]}>
            {error}
          </Text>
        </Pressable>
      )}
      <View style={styles.box}>
        <TextInput
          multiline
          value={text}
          onChangeText={(t) => voice.edit(t, target)}
          editable={editable}
          placeholder={hint}
          placeholderTextColor={colors.muted}
          accessibilityLabel="Message"
          autoCapitalize={json ? 'none' : 'sentences'}
          autoCorrect={!json}
          style={[styles.input, json && styles.mono]}
        />
        <View style={styles.side}>
          {drafting ? (
            <>
              <Pressable
                accessibilityRole="button"
                accessibilityLabel="Discard"
                accessibilityState={{ disabled: sending }}
                disabled={sending}
                onPress={() => voice.cancel()}
                style={[styles.button, styles.discard, sending && styles.dim]}
              >
                <Ionicons name="trash-outline" size={20} color={colors.text} />
              </Pressable>
              <Pressable
                accessibilityRole="button"
                accessibilityLabel="Send"
                accessibilityState={{ busy: sending, disabled: !canSend }}
                disabled={!canSend}
                onPress={() => {
                  Keyboard.dismiss();
                  voice.send();
                }}
                style={[styles.button, styles.send, !canSend && !sending && styles.dim]}
              >
                {sending ? <ActivityIndicator color={colors.bg} /> : <Ionicons name="send" size={20} color={colors.bg} />}
              </Pressable>
            </>
          ) : (
            <Pressable
              accessibilityRole="button"
              accessibilityLabel={recording ? 'Stop recording' : state.kind === 'transcribing' ? 'Working' : 'Record'}
              accessibilityState={{ disabled: !canRecord, busy: state.kind === 'transcribing' }}
              disabled={!canRecord}
              onPress={() => {
                Keyboard.dismiss();
                pressRecord(state, target, voice.tap);
              }}
              style={[styles.record, !canRecord && state.kind !== 'transcribing' && styles.dim]}
            >
              {state.kind === 'transcribing' ? (
                <ActivityIndicator color="#fff" />
              ) : recording ? (
                <View style={styles.stop} />
              ) : (
                <Ionicons name="mic" size={28} color="#fff" />
              )}
            </Pressable>
          )}
        </View>
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  wrap: { paddingHorizontal: 12, paddingVertical: 8, gap: 4 },
  line: { color: colors.muted, fontSize: 13 },
  error: { color: colors.danger },
  box: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: colors.panel2,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: 12,
  },
  input: {
    flex: 1,
    alignSelf: 'stretch',
    minHeight: 104,
    maxHeight: 180,
    textAlignVertical: 'top',
    color: colors.text,
    fontSize: 16,
    paddingHorizontal: 12,
    paddingTop: 10,
    paddingBottom: 10,
  },
  mono: { fontFamily: MONO },
  side: { width: 68, alignItems: 'center', justifyContent: 'center', gap: 6 },
  button: { width: 52, height: 44, borderRadius: 10, alignItems: 'center', justifyContent: 'center' },
  discard: { backgroundColor: colors.panel, borderWidth: 1, borderColor: colors.border },
  send: { backgroundColor: colors.accent },
  record: { width: 56, height: 56, borderRadius: 28, backgroundColor: RED, alignItems: 'center', justifyContent: 'center' },
  stop: { width: 20, height: 20, borderRadius: 3, backgroundColor: '#fff' },
  dim: { opacity: 0.5 },
});
