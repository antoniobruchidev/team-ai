import { useRouter } from 'expo-router';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { current, useWaits } from '@/stores/waits';
import { colors } from '@/theme';
import { stripText } from '@/waits';

/** The amber bar that brings the waiting card back. On the main screen it shows while the card is pushed
 * aside; on every other app screen whenever a node waits (a tap goes back to the main screen's card).
 * A short notice ("Already answered") takes its place for a few seconds. */
export function WaitStrip({ main, bottomInset = 0 }: { main: boolean; bottomInset?: number }) {
  const router = useRouter();
  const wait = useWaits(current);
  const aside = useWaits((s) => s.aside);
  const notice = useWaits((s) => s.notice);
  const reveal = useWaits((s) => s.reveal);

  if (notice) {
    return (
      <View style={[styles.wrap, { marginBottom: 8 + bottomInset }]}>
        <View style={[styles.strip, styles.notice]} accessibilityRole="alert">
          <Text style={styles.noticeText}>{notice}</Text>
        </View>
      </View>
    );
  }
  if (!wait || (main && !aside)) return null;
  const text = stripText(wait);
  return (
    <View style={[styles.wrap, { marginBottom: 8 + bottomInset }]}>
      <Pressable
        accessibilityRole="button"
        accessibilityLabel={`${text}. Open`}
        onPress={() => {
          reveal();
          if (!main) router.navigate('/');
        }}
        style={styles.strip}
      >
        <Text style={styles.text} numberOfLines={1}>
          {text}
        </Text>
        <Text style={styles.open}>Open ↑</Text>
      </Pressable>
    </View>
  );
}

const styles = StyleSheet.create({
  wrap: { paddingHorizontal: 12, marginTop: 8 },
  strip: {
    minHeight: 44,
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    paddingHorizontal: 12,
    borderRadius: 12,
    backgroundColor: colors.superAmber,
  },
  text: { flex: 1, color: '#1a1300', fontSize: 15, fontWeight: '600' },
  open: { color: '#1a1300', fontSize: 15, fontWeight: '600' },
  notice: { backgroundColor: colors.panel2, borderWidth: 1, borderColor: colors.border, justifyContent: 'center' },
  noticeText: { color: colors.text, fontSize: 15 },
});
