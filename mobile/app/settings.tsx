import Constants from 'expo-constants';
import { useRouter } from 'expo-router';
import { useEffect, useState } from 'react';
import { Alert, Linking, Pressable, ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { cachedSession, clearSession, loadSession, type Session } from '@/session';
import {
  ATTRIBUTION_TEXT,
  ATTRIBUTION_URL,
  LANGUAGES,
  SHELL_IDLE_LINE,
  SIGN_OUT_QUESTION,
  TV_ADDRESS_INVALID,
  TV_ADDRESS_LINE,
  deviceLine,
  hostOf,
  normaliseTvAddress,
  shellLine,
  signOut,
  showLanguagePicker,
  transcriptionChoices,
  transcriptionNote,
  versionLine,
} from '@/settings';
import { removeToken } from '@/usePush';
import { usePrefs } from '@/stores/prefs';
import { colors } from '@/theme';
import { useUnlock } from '@/unlock';
import { onPhone } from '@/voice/transcribe';

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <View style={styles.section}>
      <Text style={styles.sectionTitle}>{title}</Text>
      {children}
    </View>
  );
}

function Segments<V extends string>(props: {
  choices: { value: V; label: string; disabled?: boolean }[];
  value: V;
  onPick: (v: V) => void;
}) {
  return (
    <View style={styles.segments}>
      {props.choices.map((c) => {
        const selected = c.value === props.value;
        return (
          <Pressable
            key={c.value}
            accessibilityRole="button"
            accessibilityLabel={c.label}
            accessibilityState={{ selected, disabled: !!c.disabled }}
            disabled={c.disabled}
            onPress={() => props.onPick(c.value)}
            style={[styles.segment, selected && styles.segmentOn, c.disabled && styles.disabled]}
          >
            <Text style={[styles.segmentText, selected && styles.segmentTextOn]}>{c.label}</Text>
          </Pressable>
        );
      })}
    </View>
  );
}

export default function SettingsScreen() {
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const [session, setSession] = useState<Session | null>(cachedSession());
  // null until the phone says whether it has a speech recogniser.
  const [available, setAvailable] = useState<boolean | null>(null);
  const { transcribeOn, phoneLanguage, tvAddress, set } = usePrefs();
  const [tvText, setTvText] = useState(tvAddress ?? '');
  const [tvInvalid, setTvInvalid] = useState(false);
  const saveTv = () => {
    const next = normaliseTvAddress(tvText);
    setTvInvalid(next === null && tvText.trim() !== '');
    if (next === null && tvText.trim() !== '') return;
    setTvText(next ?? '');
    void set({ tvAddress: next });
  };
  const { held, lock } = useUnlock();

  useEffect(() => {
    let live = true;
    void loadSession().then((s) => live && setSession(s));
    void onPhone('it-IT')
      .available()
      .then((ok) => live && setAvailable(ok));
    return () => {
      live = false;
    };
  }, []);

  const askSignOut = () =>
    Alert.alert(SIGN_OUT_QUESTION, undefined, [
      { text: 'Cancel', style: 'cancel' },
      { text: 'Sign out', style: 'destructive', onPress: () => void signOut({ removeToken, lock, clear: clearSession }) },
    ]);

  return (
    <View style={{ flex: 1, backgroundColor: colors.bg, paddingTop: insets.top + 6 }}>
      <View style={styles.header}>
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Back"
          onPress={() => (router.canGoBack() ? router.back() : router.replace('/'))}
          style={styles.back}
        >
          <Text style={styles.backText}>Back</Text>
        </Pressable>
        <Text style={styles.title}>Settings</Text>
      </View>
      <ScrollView contentContainerStyle={{ padding: 14, paddingBottom: insets.bottom + 24, gap: 18 }}>
        <Section title="Server">
          <Text style={styles.line} selectable>
            {hostOf(session?.base ?? null)}
          </Text>
          <Text style={styles.muted}>{deviceLine(session?.device ?? null)}</Text>
          <Pressable accessibilityRole="button" accessibilityLabel="Sign out" onPress={askSignOut} style={styles.button}>
            <Text style={styles.dangerText}>Sign out</Text>
          </Pressable>
        </Section>

        <Section title="Transcription">
          <Segments
            choices={transcriptionChoices(available)}
            value={transcribeOn}
            onPick={(v) => void set({ transcribeOn: v })}
          />
          <Text style={styles.muted}>{transcriptionNote(transcribeOn, available)}</Text>
          {showLanguagePicker(transcribeOn, available) && (
            <>
              <Text style={styles.label}>Language</Text>
              <Segments choices={LANGUAGES} value={phoneLanguage} onPick={(v) => void set({ phoneLanguage: v })} />
            </>
          )}
        </Section>

        <Section title="TV address">
          <TextInput
            accessibilityLabel="TV address"
            value={tvText}
            onChangeText={setTvText}
            onEndEditing={saveTv}
            placeholder="https://tv.example.com"
            placeholderTextColor={colors.muted}
            autoCapitalize="none"
            autoCorrect={false}
            keyboardType="url"
            style={styles.input}
          />
          <Text style={styles.muted}>{tvInvalid ? TV_ADDRESS_INVALID : TV_ADDRESS_LINE}</Text>
        </Section>

        <Section title="Shell">
          <Text style={styles.line}>{shellLine(held)}</Text>
          <Pressable
            accessibilityRole="button"
            accessibilityLabel="Lock now"
            accessibilityState={{ disabled: !held }}
            disabled={!held}
            onPress={() => void lock()}
            style={[styles.button, !held && styles.disabled]}
          >
            <Text style={styles.buttonText}>Lock now</Text>
          </Pressable>
          <Text style={styles.muted}>{SHELL_IDLE_LINE}</Text>
        </Section>

        <Section title="About">
          <Text style={styles.line}>TeamAI</Text>
          <Text style={styles.muted}>{versionLine(Constants.expoConfig?.version)}</Text>
          <Pressable
            accessibilityRole="link"
            accessibilityLabel={ATTRIBUTION_TEXT}
            onPress={() => Linking.openURL(ATTRIBUTION_URL).catch(() => undefined)}
            style={styles.linkBox}
          >
            <Text style={styles.link}>{ATTRIBUTION_TEXT}</Text>
          </Pressable>
        </Section>
      </ScrollView>
    </View>
  );
}

const styles = StyleSheet.create({
  header: { flexDirection: 'row', alignItems: 'center', gap: 12, paddingHorizontal: 10 },
  back: { minWidth: 40, height: 40, alignItems: 'center', justifyContent: 'center' },
  backText: { color: colors.accent, fontSize: 16 },
  title: { color: colors.text, fontSize: 18, fontWeight: '600' },
  section: { gap: 8 },
  sectionTitle: { color: colors.muted, fontSize: 13, fontWeight: '600', textTransform: 'uppercase' },
  line: { color: colors.text, fontSize: 16 },
  muted: { color: colors.muted, fontSize: 14 },
  label: { color: colors.text, fontSize: 14, marginTop: 4 },
  button: {
    minHeight: 44,
    justifyContent: 'center',
    alignItems: 'center',
    borderRadius: 8,
    backgroundColor: colors.panel2,
    borderWidth: 1,
    borderColor: colors.border,
  },
  buttonText: { color: colors.text, fontSize: 16 },
  dangerText: { color: colors.danger, fontSize: 16 },
  disabled: { opacity: 0.4 },
  input: {
    minHeight: 44,
    paddingHorizontal: 12,
    borderRadius: 8,
    backgroundColor: colors.panel2,
    borderWidth: 1,
    borderColor: colors.border,
    color: colors.text,
    fontSize: 16,
  },
  segments: { flexDirection: 'row', gap: 8 },
  segment: {
    flex: 1,
    minHeight: 44,
    justifyContent: 'center',
    alignItems: 'center',
    borderRadius: 8,
    backgroundColor: colors.panel2,
    borderWidth: 1,
    borderColor: colors.border,
  },
  segmentOn: { borderColor: colors.accent },
  segmentText: { color: colors.muted, fontSize: 15 },
  segmentTextOn: { color: colors.accent, fontWeight: '600' },
  linkBox: { minHeight: 44, justifyContent: 'center' },
  link: { color: colors.accent, fontSize: 16, textDecorationLine: 'underline' },
});
