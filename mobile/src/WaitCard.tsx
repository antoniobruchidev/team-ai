import { useState } from 'react';
import { KeyboardAvoidingView, Platform, Pressable, ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';
import { keyboardBehavior } from '@/keyboardBehavior';
import { Markdown } from '@/Markdown';
import { WaitDisplay } from '@/WaitMedia';
import { MONO } from '@/mono';
import { current, useWaits } from '@/stores/waits';
import { colors } from '@/theme';
import { buttonsOf, cardKind, choicesOf, detailsText, kindLabel, parseJsonAnswer, waitKey, type Wait } from '@/waits';

/** The oldest node of the picked workflow waiting for the owner, over both panes of the main screen. */
export function WaitCard() {
  const wait = useWaits(current);
  if (!wait) return null;
  return <Card key={waitKey(wait)} wait={wait} />;
}

function Card({ wait }: { wait: Wait }) {
  const kind = cardKind(wait);
  const sending = useWaits((s) => s.sending);
  const error = useWaits((s) => s.error);
  const draft = useWaits((s) => s.draft);
  const answerAny = useWaits((s) => s.answer);
  const setAside = useWaits((s) => s.setAside);
  const setDraft = useWaits((s) => s.setDraft);
  const [jsonError, setJsonError] = useState<string | null>(null);
  const slug = useWaits((s) => s.slug);
  const label = kindLabel(wait);
  // Answers only the wait drawn here: if a poll put another in its place meanwhile, nothing is sent.
  const answer = (value: unknown) => answerAny(value, waitKey(wait));

  const sendDraft = () => {
    if (kind === 'json') {
      const parsed = parseJsonAnswer(draft);
      if (!parsed.ok) return setJsonError(parsed.message);
      void answer(parsed.value);
    } else {
      void answer(draft);
    }
  };

  let body: React.ReactNode = null;
  let footer: React.ReactNode = null;
  if (kind === 'text' || kind === 'json') {
    body = (
      <>
        {!!wait.prompt && <Text style={styles.prompt}>{wait.prompt}</Text>}
        <TextInput
          multiline
          value={draft}
          onChangeText={(t) => {
            setDraft(t);
            setJsonError(null);
          }}
          editable={!sending}
          placeholder={kind === 'json' ? '{ }' : 'Your answer'}
          placeholderTextColor={colors.muted}
          autoCapitalize={kind === 'json' ? 'none' : 'sentences'}
          autoCorrect={kind !== 'json'}
          style={[styles.input, kind === 'json' && styles.mono]}
          accessibilityLabel="Your answer"
        />
        {!!jsonError && <Text style={styles.error}>{jsonError}</Text>}
      </>
    );
    footer = <Button text="Send" onPress={sendDraft} disabled={sending || (kind === 'text' && !draft.trim())} />;
  } else if (kind === 'boolean') {
    body = !!wait.prompt && <Text style={styles.prompt}>{wait.prompt}</Text>;
    footer = (
      <>
        <Button text="No" ghost big onPress={() => void answer(false)} disabled={sending} />
        <Button text="Yes" big onPress={() => void answer(true)} disabled={sending} />
      </>
    );
  } else if (kind === 'picker') {
    body = (
      <>
        {!!wait.prompt && <Text style={styles.prompt}>{wait.prompt}</Text>}
        {choicesOf(wait).map((c) => {
          const details = detailsText(c.details);
          return (
            <Pressable
              key={c.id}
              accessibilityRole="button"
              accessibilityLabel={details ? `${c.label}, ${details}` : c.label}
              disabled={sending}
              onPress={() => void answer(c.id)}
              style={({ pressed }) => [styles.choice, pressed && styles.choicePressed, sending && styles.busy]}
            >
              <Text style={styles.choiceLabel}>{c.label}</Text>
              {!!details && (
                <Text style={styles.choiceDetails} numberOfLines={2}>
                  {details}
                </Text>
              )}
            </Pressable>
          );
        })}
      </>
    );
  } else if (kind === 'display') {
    body = (
      <WaitDisplay wait={wait} slug={slug}>
        <Markdown text={wait.prompt} />
      </WaitDisplay>
    );
    const buttons = buttonsOf(wait);
    footer = buttons.map((b, i) => (
      <Button key={`${i}:${b}`} text={b} ghost={i < buttons.length - 1} onPress={() => void answer(b)} disabled={sending} />
    ));
  }

  return (
    <KeyboardAvoidingView style={styles.card} behavior={keyboardBehavior(Platform.OS)}>
      <View style={styles.header}>
        <Text style={[styles.tag, { backgroundColor: label === 'Human input' ? colors.superAmber : colors.superGreen }]}>{label}</Text>
        <Text style={styles.name} numberOfLines={1}>
          {wait.name}
        </Text>
        <Pressable accessibilityRole="button" accessibilityLabel="Put the card aside" onPress={() => setAside(true)} hitSlop={8}>
          <Text style={styles.aside}>Aside ↓</Text>
        </Pressable>
      </View>
      <ScrollView
        style={styles.body}
        contentContainerStyle={styles.bodyContent}
        keyboardShouldPersistTaps="handled"
        keyboardDismissMode="interactive"
      >
        {body}
      </ScrollView>
      {!!error && (
        <Text style={[styles.error, styles.footerError]} accessibilityRole="alert">
          {error}
        </Text>
      )}
      {footer && <View style={styles.footer}>{footer}</View>}
    </KeyboardAvoidingView>
  );
}

function Button(props: { text: string; onPress: () => void; disabled: boolean; ghost?: boolean; big?: boolean }) {
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={props.text}
      disabled={props.disabled}
      onPress={props.onPress}
      style={[styles.button, props.ghost && styles.ghost, props.big && styles.big, props.disabled && styles.busy]}
    >
      <Text style={[styles.buttonText, props.ghost && styles.ghostText, props.big && styles.bigText]} numberOfLines={1}>
        {props.text}
      </Text>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  card: { position: 'absolute', top: 0, right: 0, bottom: 0, left: 0, backgroundColor: colors.bg },
  header: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    paddingHorizontal: 14,
    paddingVertical: 12,
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: colors.border,
  },
  tag: {
    color: '#111',
    fontSize: 12,
    fontWeight: '700',
    borderRadius: 9,
    overflow: 'hidden',
    paddingHorizontal: 8,
    paddingVertical: 2,
  },
  name: { flex: 1, color: colors.text, fontSize: 16, fontWeight: '600' },
  aside: { color: colors.accent, fontSize: 14 },
  body: { flex: 1 },
  bodyContent: { padding: 14, gap: 8 },
  prompt: { color: colors.text, fontSize: 16, marginBottom: 4 },
  input: {
    minHeight: 150,
    maxHeight: 300,
    textAlignVertical: 'top',
    backgroundColor: colors.panel2,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: 10,
    color: colors.text,
    fontSize: 15,
    padding: 10,
  },
  mono: { fontFamily: MONO },
  choice: {
    backgroundColor: colors.panel2,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 10,
    minHeight: 48,
    justifyContent: 'center',
  },
  choicePressed: { borderColor: colors.accent },
  choiceLabel: { color: colors.text, fontSize: 15 },
  choiceDetails: { color: colors.muted, fontSize: 12, marginTop: 2 },
  footer: {
    flexDirection: 'row',
    gap: 8,
    paddingHorizontal: 14,
    paddingVertical: 12,
    borderTopWidth: StyleSheet.hairlineWidth,
    borderTopColor: colors.border,
  },
  button: {
    flex: 1,
    minHeight: 44,
    alignItems: 'center',
    justifyContent: 'center',
    borderRadius: 10,
    backgroundColor: colors.accent,
    paddingHorizontal: 10,
  },
  ghost: { backgroundColor: colors.panel2, borderWidth: 1, borderColor: colors.border },
  big: { minHeight: 72 },
  buttonText: { color: '#08121f', fontSize: 15, fontWeight: '600' },
  ghostText: { color: colors.text },
  bigText: { fontSize: 20 },
  busy: { opacity: 0.5 },
  error: { color: colors.danger, fontSize: 13 },
  footerError: { paddingHorizontal: 14, paddingTop: 8 },
});
