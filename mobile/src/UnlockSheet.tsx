import { useEffect, useState } from 'react';
import { ActivityIndicator, AppState, KeyboardAvoidingView, Modal, Platform, Pressable, StyleSheet, Text, TextInput, View } from 'react-native';
import { keyboardBehavior } from '@/keyboardBehavior';
import { cachedSession } from '@/session';
import { cancelUnlock, promptText, submitPassword, useUnlock } from '@/unlock';
import { colors } from '@/theme';

/** The shell password prompt. Mounted once, in the signed-in part of the layout. The password lives
 * in this field only until Unlock is pressed: it is cleared before the request goes. It names the server
 * and what the password is for, and the app going to the background cancels it. */
export function UnlockSheet() {
  const { prompting, busy, error, reason } = useUnlock();
  const [password, setPassword] = useState('');
  const text = promptText(cachedSession()?.base ?? null, reason);

  useEffect(() => {
    if (!prompting) setPassword('');
  }, [prompting]);

  useEffect(() => {
    if (!prompting) return;
    const sub = AppState.addEventListener('change', (s) => {
      if (s === 'background') cancelUnlock();
    });
    return () => sub.remove();
  }, [prompting]);

  const send = () => {
    if (!password || busy) return;
    const typed = password;
    setPassword('');
    void submitPassword(typed);
  };

  return (
    <Modal transparent animationType="fade" visible={prompting} onRequestClose={cancelUnlock}>
      <KeyboardAvoidingView style={styles.backdrop} behavior={keyboardBehavior(Platform.OS)}>
        <View style={styles.card}>
          <Text style={styles.title}>{text.title}</Text>
          <Text style={styles.hint}>{text.hint}</Text>
          <TextInput
            style={styles.input}
            value={password}
            onChangeText={setPassword}
            onSubmitEditing={send}
            secureTextEntry
            autoFocus
            autoCapitalize="none"
            autoCorrect={false}
            autoComplete="off"
            textContentType="none"
            placeholder="Shell password"
            placeholderTextColor={colors.muted}
            accessibilityLabel="Shell password"
            editable={!busy}
          />
          {!!error && (
            <Text style={styles.error} accessibilityRole="alert">
              {error}
            </Text>
          )}
          <View style={styles.row}>
            <Pressable accessibilityRole="button" accessibilityLabel="Cancel" onPress={cancelUnlock} style={styles.button}>
              <Text style={styles.buttonText}>Cancel</Text>
            </Pressable>
            <Pressable
              accessibilityRole="button"
              accessibilityLabel="Unlock"
              accessibilityState={{ disabled: busy || !password }}
              disabled={busy || !password}
              onPress={send}
              style={[styles.button, styles.primary, (busy || !password) && styles.disabled]}
            >
              {busy ? <ActivityIndicator color={colors.bg} /> : <Text style={[styles.buttonText, styles.primaryText]}>Unlock</Text>}
            </Pressable>
          </View>
        </View>
      </KeyboardAvoidingView>
    </Modal>
  );
}

const styles = StyleSheet.create({
  backdrop: { flex: 1, backgroundColor: 'rgba(0,0,0,0.6)', justifyContent: 'center', padding: 24 },
  card: { backgroundColor: colors.panel, borderRadius: 12, borderWidth: 1, borderColor: colors.border, padding: 16, gap: 10 },
  title: { color: colors.text, fontSize: 18, fontWeight: '600' },
  hint: { color: colors.muted, fontSize: 14 },
  input: {
    backgroundColor: colors.bg,
    borderColor: colors.border,
    borderWidth: 1,
    borderRadius: 8,
    color: colors.text,
    fontSize: 16,
    paddingHorizontal: 12,
    paddingVertical: 10,
  },
  error: { color: colors.danger, fontSize: 14 },
  row: { flexDirection: 'row', justifyContent: 'flex-end', gap: 10, marginTop: 4 },
  button: { minWidth: 88, minHeight: 44, alignItems: 'center', justifyContent: 'center', borderRadius: 8, backgroundColor: colors.panel2, paddingHorizontal: 14 },
  buttonText: { color: colors.text, fontSize: 16 },
  primary: { backgroundColor: colors.accent },
  primaryText: { color: colors.bg, fontWeight: '600' },
  disabled: { opacity: 0.5 },
});
