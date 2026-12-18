import { useEffect, useRef, useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { api } from '@/api';
import { reportFailure } from '@/authSignal';
import type { MenuChoice } from '@/menu';
import { keyRequest, MENU_SETTLE_MS, type MenuTarget } from '@/operatorPane';
import { colors } from '@/theme';

/** One button per choice of the on-screen menu (an Operator's or Super's), and Esc. A tap posts the key
 * once (never again after a timeout); `onSent` runs when the server took it, so the pane can hide this menu until the screen
 * changes. Mount it keyed by the menu: the buttons wake MENU_SETTLE_MS after a menu appears, so a tap meant
 * for the menu before cannot land on this one. */
export function Choices({ target, choices, onSent }: { target: MenuTarget; choices: MenuChoice[]; onSent: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [settled, setSettled] = useState(false);
  const inFlight = useRef(false);

  useEffect(() => {
    const id = setTimeout(() => setSettled(true), MENU_SETTLE_MS);
    return () => clearTimeout(id);
  }, []);

  const press = async (key: string) => {
    if (inFlight.current || !settled) return;
    inFlight.current = true;
    setBusy(true);
    setError('');
    try {
      const { path, unlock } = keyRequest(target);
      await api(path, { method: 'POST', json: { key }, unlock });
      onSent();
    } catch (e) {
      reportFailure(e);
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };

  const button = (key: string, label: string, text: string) => (
    <Pressable
      key={key}
      accessibilityRole="button"
      accessibilityLabel={label}
      disabled={busy || !settled}
      onPress={() => void press(key)}
      style={[styles.button, (busy || !settled) && styles.busy]}
    >
      <Text style={styles.text}>{text}</Text>
    </Pressable>
  );

  return (
    <View style={styles.box}>
      {!!error && <Text style={styles.error}>{error}</Text>}
      {choices.map((c) => button(c.key, c.label, `${c.key}  ${c.label}`))}
      {button('esc', 'Esc', 'Esc')}
    </View>
  );
}

const styles = StyleSheet.create({
  box: { position: 'absolute', left: 0, right: 0, bottom: 0, padding: 8, gap: 6, backgroundColor: colors.panel },
  button: { minHeight: 44, justifyContent: 'center', paddingHorizontal: 12, borderRadius: 8, backgroundColor: colors.panel2, borderWidth: 1, borderColor: colors.border },
  busy: { opacity: 0.5 },
  text: { color: colors.text, fontSize: 15 },
  error: { color: colors.danger, fontSize: 13 },
});
