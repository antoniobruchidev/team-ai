import { MaterialCommunityIcons } from '@expo/vector-icons';
import { type ReactNode, useEffect, useRef, useState } from 'react';
import { Pressable, ScrollView, StyleSheet, Text, useWindowDimensions, View } from 'react-native';
import { api } from '@/api';
import { reportFailure } from '@/authSignal';
import type { MenuChoice } from '@/menu';
import { keyRequest, MENU_SETTLE_MS, textRequest, type MenuTarget } from '@/operatorPane';
import { ARROW, leastHeight, moreBelow, overflows } from '@/sessionView';
import { colors } from '@/theme';

/** One button per choice of the on-screen menu (an Operator's or Super's), and Esc. A tap posts the key
 * once (never again after a timeout); `onSent` runs when the server took it, so the pane can hide this menu until the screen
 * changes. Above them stands what the menu asks, or, when that could not be read (`question` null), where
 * to see it; nothing when `question` is left out. Mount it keyed by the menu and its question: the buttons
 * wake MENU_SETTLE_MS after a menu appears, so a tap meant for the menu before cannot land on this one.
 *  With `onDismiss` it is a question asked in a message, with no menu on the screen: a tap sends the choice
 * itself as the owner's message, and `Not now` stands in for Esc. */
export function Choices({
  target,
  choices,
  question,
  onTerminal,
  onSent,
  onDismiss,
}: {
  target: MenuTarget;
  choices: MenuChoice[];
  question?: string | null;
  onTerminal: () => void;
  onSent: () => void;
  onDismiss?: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [settled, setSettled] = useState(false);
  const inFlight = useRef(false);

  useEffect(() => {
    const id = setTimeout(() => setSettled(true), MENU_SETTLE_MS);
    return () => clearTimeout(id);
  }, []);

  const press = async (key: string, label: string) => {
    if (inFlight.current || !settled) return;
    inFlight.current = true;
    setBusy(true);
    setError('');
    try {
      const { path, unlock } = onDismiss ? textRequest(target) : keyRequest(target);
      await api(path, { method: 'POST', json: onDismiss ? { text: label } : { key }, unlock });
      onSent();
    } catch (e) {
      reportFailure(e);
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };

  const button = (key: string, label: string, text: string, onPress: () => void = () => void press(key, label)) => (
    <Pressable
      key={key}
      accessibilityRole="button"
      accessibilityLabel={label}
      disabled={busy || !settled}
      onPress={onPress}
      style={[styles.button, (busy || !settled) && styles.busy]}
    >
      <Text style={styles.text}>{text}</Text>
    </Pressable>
  );

  return (
    <View style={styles.box}>
      {question === null && (
        <View style={styles.unread}>
          <Text style={styles.unreadText}>Open the terminal to see the question</Text>
          <Pressable accessibilityRole="button" accessibilityLabel="Terminal" onPress={onTerminal} style={styles.button}>
            <Text style={styles.text}>Terminal</Text>
          </Pressable>
        </View>
      )}
      {!!question && <Question text={question} />}
      {!!error && <Text style={styles.error}>{error}</Text>}
      <Scrolled least={BUTTONS_LEAST}>
        <View style={styles.buttons}>
          {choices.map((c) => button(c.key, c.label, `${c.key}  ${c.label}`))}
          {onDismiss ? button('later', 'Not now', 'Not now', onDismiss) : button('esc', 'Esc', 'Esc')}
        </View>
      </Scrolled>
    </View>
  );
}

const QUESTION_LINES = 8;
const QUESTION_LEAST = 3;
const LINE_HEIGHT = 20;
/** One button and a part of the next, which shows that there are more. */
const BUTTONS_LEAST = 72;

/** The whole question from its start, a few lines at a time. */
function Question({ text }: { text: string }) {
  const { fontScale } = useWindowDimensions();
  const line = LINE_HEIGHT * fontScale;
  return (
    <Scrolled most={QUESTION_LINES * line} least={QUESTION_LEAST * line}>
      <Text selectable style={styles.questionText}>
        {text}
      </Text>
    </Scrolled>
  );
}

/** As high as its content, up to `most`; it gives way when the pane is too small, down to `least`. An
 * arrow under it stays for as long as there is more below. */
function Scrolled({ most, least, children }: { most?: number; least: number; children: ReactNode }) {
  const [size, setSize] = useState({ offset: 0, viewport: 0, content: 0 });
  return (
    <View style={{ flexShrink: 1, minHeight: leastHeight(size, least) }}>
      <ScrollView
        style={{ flexGrow: 0, maxHeight: most }}
        persistentScrollbar
        scrollEventThrottle={100}
        onLayout={(e) => {
          const viewport = e.nativeEvent.layout.height;
          setSize((s) => ({ ...s, viewport }));
        }}
        onContentSizeChange={(_w, content) => setSize((s) => ({ ...s, content }))}
        onScroll={(e) => {
          const offset = e.nativeEvent.contentOffset.y;
          setSize((s) => ({ ...s, offset }));
        }}
      >
        {children}
      </ScrollView>
      {/* Its room is kept once there was more, so reaching the end moves nothing. */}
      {overflows(size) && (
        <View style={styles.more}>
          {moreBelow(size) && <MaterialCommunityIcons name="chevron-double-down" size={ARROW} color={colors.accent} />}
        </View>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  box: { flexShrink: 1, padding: 8, gap: 6, backgroundColor: colors.panel },
  button: { minHeight: 44, justifyContent: 'center', paddingHorizontal: 12, borderRadius: 8, backgroundColor: colors.panel2, borderWidth: 1, borderColor: colors.border },
  busy: { opacity: 0.5 },
  text: { color: colors.text, fontSize: 15 },
  buttons: { gap: 6 },
  questionText: { color: colors.text, fontSize: 14, lineHeight: LINE_HEIGHT, paddingHorizontal: 4 },
  more: { height: ARROW, alignItems: 'center' },
  unread: { flexDirection: 'row', alignItems: 'center', gap: 10, paddingHorizontal: 4 },
  unreadText: { flex: 1, color: colors.text, fontSize: 14 },
  error: { color: colors.danger, fontSize: 13 },
});
