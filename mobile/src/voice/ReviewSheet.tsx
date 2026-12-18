import { ActivityIndicator, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import { useWorkflows } from '@/stores/workflows';
import { colors } from '@/theme';
import type { Target } from './flow';
import { reviewTarget } from './recordTap';
import { useVoice, voice } from './voice';

function useTargetName(target: Target | null): string {
  const list = useWorkflows((s) => s.list);
  if (!target) return '';
  if (target.kind === 'super') return 'Super';
  if (target.kind === 'answer') return 'the card';
  return list.find((w) => w.slug === target.slug)?.name ?? target.slug;
}

/** The heard text, read-only, with Send and Cancel, over the lower part of the pane area, whichever pane
 * shows. It names where the text goes (the flow's captured target). */
export function ReviewSheet() {
  const state = useVoice();
  const target = reviewTarget(state);
  const name = useTargetName(target);
  if (!target || (state.kind !== 'review' && state.kind !== 'sending')) return null;
  const sending = state.kind === 'sending';

  return (
    <View style={styles.sheet}>
      <Text style={styles.to}>To {name}</Text>
      <ScrollView style={styles.scroll} contentContainerStyle={styles.scrollInner}>
        <Text selectable style={styles.text}>
          {state.text}
        </Text>
      </ScrollView>
      <View style={styles.row}>
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Cancel"
          disabled={sending}
          onPress={() => voice.cancel()}
          style={[styles.btn, styles.cancel, sending && styles.dim]}
        >
          <Text style={styles.cancelText}>Cancel</Text>
        </Pressable>
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Send"
          accessibilityState={{ busy: sending, disabled: sending }}
          disabled={sending}
          onPress={() => voice.send()}
          style={[styles.btn, styles.send]}
        >
          {sending ? <ActivityIndicator color={colors.bg} /> : <Text style={styles.sendText}>Send</Text>}
        </Pressable>
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  sheet: {
    position: 'absolute',
    left: 0,
    right: 0,
    bottom: 0,
    maxHeight: '55%',
    padding: 12,
    gap: 8,
    backgroundColor: colors.panel,
    borderTopWidth: 1,
    borderTopColor: colors.border,
    borderTopLeftRadius: 12,
    borderTopRightRadius: 12,
  },
  to: { color: colors.muted, fontSize: 13 },
  scroll: { flexGrow: 0 },
  scrollInner: { paddingVertical: 2 },
  text: { color: colors.text, fontSize: 16, lineHeight: 22 },
  row: { flexDirection: 'row', gap: 10 },
  btn: { flex: 1, minHeight: 44, borderRadius: 8, alignItems: 'center', justifyContent: 'center' },
  cancel: { backgroundColor: colors.panel2, borderWidth: 1, borderColor: colors.border },
  cancelText: { color: colors.text, fontSize: 16 },
  send: { backgroundColor: colors.accent },
  sendText: { color: colors.bg, fontSize: 16, fontWeight: '600' },
  dim: { opacity: 0.5 },
});
