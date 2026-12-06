import { useFocusEffect, useLocalSearchParams, useRouter } from 'expo-router';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, KeyboardAvoidingView, Platform, Pressable, ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { api, ApiError } from '@/api';
import { reportFailure } from '@/authSignal';
import { KEY_ROW, keyBytes, shellView, utf8, type Handoff, type KeyName } from '@/handed';
import { keyboardBehavior } from '@/keyboardBehavior';
import { latest } from '@/latest';
import { startPolling } from '@/polling';
import { colors } from '@/theme';
import { TerminalView, type TerminalViewHandle } from '@/TerminalView';
import { useUnlock } from '@/unlock';

const MONO = Platform.select({ ios: 'Menlo', default: 'monospace' });
const STATE_POLL_MS = 3_000;
/** The backend ignores an Enter that comes too soon after a viewer attached: Run waits this long after
 * the terminal first shows something. */
const RUN_SETTLE_MS = 600;
const KEY_LABEL: Record<KeyName, string> = { Enter: 'Enter', 'Ctrl-C': 'Ctrl-C', Tab: 'Tab', Up: '↑', Down: '↓', Left: '←', Right: '→' };

const param = (v: string | string[] | undefined): string => (typeof v === 'string' ? v : '');
const isGone = (e: unknown) => e instanceof ApiError && e.status === 404;
const isLocked = (e: unknown) => e instanceof ApiError && e.code === 'shell_locked';

function endMarker(h: Handoff): string | null {
  if (h.state === 'waiting' || h.state === 'running') return null;
  return h.state === 'exited' ? `exit ${h.exit ?? '?'}` : h.state;
}

/** A command an agent handed over, run as the owner's own user on their machine. Behind the shell
 * unlock: nothing is asked for before it is held. The command never runs by opening this screen: the
 * backend waits for a bare Enter, which only the Run button sends, once. */
export default function ShellScreen() {
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const params = useLocalSearchParams<{ id: string; slug: string }>();
  const id = param(params.id);
  const slug = param(params.slug);
  const path = `/api/workflows/${encodeURIComponent(slug)}/shell/${encodeURIComponent(id)}`;
  const { held, ensure, lapsed } = useUnlock();
  // ensure() has resolved true here: only then is the command asked for or the socket opened.
  const [asked, setAsked] = useState(false);
  const [detail, setDetail] = useState<Handoff | null>(null);
  const [closed, setClosed] = useState<number | null>(null);
  const [error, setError] = useState('');
  // A new number mounts a fresh terminal, whose socket carries the unlock held now.
  const [session, setSession] = useState(0);
  const [ready, setReady] = useState(false);
  const [ran, setRan] = useState(false);
  const [typed, setTyped] = useState('');
  const [closing, setClosing] = useState(false);
  const ranOnce = useRef(false);
  const closeInFlight = useRef(false);
  const settle = useRef<ReturnType<typeof setTimeout> | null>(null);
  const term = useRef<TerminalViewHandle>(null);
  const ticket = useRef(latest()).current;

  const view = shellView({ held, state: detail?.state ?? null, closedCode: closed, ran });

  const unlock = useCallback(async () => {
    if (await ensure()) setAsked(true);
  }, [ensure]);

  useEffect(() => {
    void unlock();
  }, [unlock]);

  // The command, read with the unlock. A device the server thinks is locked gets it without the text.
  useEffect(() => {
    if (!asked || !held || !id || !slug) {
      if (!held) setDetail(null);
      return;
    }
    const current = ticket();
    api<Handoff>(path, { unlock: true }).then(
      (h) => {
        if (!current()) return;
        if (h.locked || h.command === null) {
          setDetail(null);
          lapsed();
          return;
        }
        setDetail(h);
        setError('');
      },
      (e) => {
        reportFailure(e);
        if (!current()) return;
        if (isGone(e)) setClosed(4404);
        else setError('Could not load the command, so it cannot be run here.');
      },
    );
  }, [asked, held, id, slug, path, session, ticket, lapsed]);

  // Its state, read without the unlock: watching must not keep the unlock alive. The text read above stays.
  const hasDetail = detail !== null;
  useFocusEffect(
    useCallback(() => {
      if (!hasDetail) return;
      return startPolling(() => {
        api<Handoff>(path).then(
          (h) => setDetail((d) => (d && d.id === h.id ? { ...d, state: h.state, exit: h.exit } : d)),
          (e) => {
            reportFailure(e);
            if (isGone(e)) setClosed(4404);
          },
        );
      }, STATE_POLL_MS);
    }, [hasDetail, path]),
  );

  // A 4423 whose unlock came back (here or elsewhere): a fresh terminal.
  useEffect(() => {
    if (closed !== 4423 || !held) return;
    setClosed(null);
    setReady(false);
    setSession((n) => n + 1);
  }, [closed, held]);

  useEffect(() => () => {
    if (settle.current) clearTimeout(settle.current);
  }, []);

  const onClosed = (code: number) => {
    if (settle.current) clearTimeout(settle.current);
    settle.current = null;
    setClosed(code);
    setReady(false);
    if (code === 4423) {
      setDetail(null);
      lapsed();
    }
  };

  const onScreen = (lines: string[]) => {
    if (ready || settle.current || !lines.some((l) => l.trim())) return;
    settle.current = setTimeout(() => {
      settle.current = null;
      setReady(true);
    }, RUN_SETTLE_MS);
  };

  const run = () => {
    if (ranOnce.current || !view.run || !ready) return;
    ranOnce.current = true;
    setRan(true);
    term.current?.send(keyBytes('Enter'));
  };

  const key = (name: KeyName) => {
    if (view.keys) term.current?.send(keyBytes(name));
  };

  const sendTyped = () => {
    if (!view.keys || !typed) return;
    term.current?.send(utf8(typed));
    setTyped('');
  };

  const close = () => {
    if (closeInFlight.current) return;
    Alert.alert('Close this command?', undefined, [
      { text: 'Cancel', style: 'cancel' },
      {
        text: 'Close',
        style: 'destructive',
        onPress: async () => {
          if (closeInFlight.current) return;
          closeInFlight.current = true;
          setClosing(true);
          setError('');
          try {
            await api(path, { method: 'DELETE', unlock: true });
            if (router.canGoBack()) router.back();
            else router.replace('/files');
          } catch (e) {
            reportFailure(e);
            if (isLocked(e)) {
              setDetail(null);
              lapsed();
            } else if (isGone(e)) setClosed(4404);
            else setError(e instanceof Error && e.message ? e.message : 'Could not close it.');
          } finally {
            closeInFlight.current = false;
            setClosing(false);
          }
        },
      },
    ]);
  };

  const marker = detail ? endMarker(detail) : null;

  return (
    <KeyboardAvoidingView
      style={[styles.screen, { paddingTop: insets.top + 6, paddingBottom: insets.bottom }]}
      behavior={keyboardBehavior(Platform.OS)}
    >
      <View style={styles.head}>
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Back"
          onPress={() => (router.canGoBack() ? router.back() : router.replace('/files'))}
          style={styles.back}
        >
          <Text style={styles.backText}>Back</Text>
        </Pressable>
        <Text style={styles.title}>{slug === 'super' ? 'Command from Super' : 'Command from the Operator'}</Text>
        <View style={styles.spacer} />
        {view.body === 'terminal' && (
          <Pressable
            accessibilityRole="button"
            accessibilityLabel="Close this command"
            disabled={closing}
            onPress={close}
            style={[styles.small, closing && styles.off]}
          >
            <Text style={styles.closeText}>Close</Text>
          </Pressable>
        )}
      </View>
      {!!error && <Text style={styles.error}>{error}</Text>}
      {view.body === 'locked' ? (
        <Centered>
          <Pressable accessibilityRole="button" onPress={() => void unlock()} style={styles.button}>
            <Text style={styles.buttonText}>Unlock to see this command</Text>
          </Pressable>
        </Centered>
      ) : view.body === 'lapsed' ? (
        <Centered>
          <Pressable accessibilityRole="button" onPress={() => void unlock()} style={styles.button}>
            <Text style={styles.buttonText}>Unlock to continue</Text>
          </Pressable>
        </Centered>
      ) : view.body === 'gone' ? (
        <Centered>
          <Text style={styles.note}>This command is gone</Text>
        </Centered>
      ) : view.body === 'denied' ? (
        <Centered>
          <Text style={styles.note}>This device may not open this command</Text>
        </Centered>
      ) : view.body === 'loading' || !detail ? (
        <Centered>
          <Text style={styles.note}>Loading…</Text>
        </Centered>
      ) : (
        <>
          <ScrollView style={styles.detail} contentContainerStyle={styles.detailInner}>
            <Text selectable style={styles.reason}>
              {detail.reason}
            </Text>
            <Text selectable style={styles.where}>
              {'in '}
              <Text style={styles.mono}>{detail.cwd}</Text>
              {` · ${[...(detail.command ?? '')].length} characters`}
            </Text>
            <Text selectable style={[styles.mono, styles.command]}>
              {detail.command}
            </Text>
          </ScrollView>
          {marker ? (
            <Text style={styles.marker}>{marker}</Text>
          ) : (
            <Text style={styles.state}>
              {ran && detail.state === 'waiting' ? 'waiting: if it does not start, press Enter below' : detail.state}
            </Text>
          )}
          <View style={styles.term}>
            <TerminalView key={session} ref={term} path={`/ws/shell/${encodeURIComponent(id)}`} unlock input onClosed={onClosed} onScreen={onScreen} />
          </View>
          {view.run ? (
            <Pressable
              accessibilityRole="button"
              accessibilityLabel="Run this command"
              disabled={!ready}
              onPress={run}
              style={[styles.button, styles.run, !ready && styles.off]}
            >
              <Text style={styles.buttonText}>{ready ? 'Run' : 'Run (waiting for the terminal)'}</Text>
            </Pressable>
          ) : (
            <View style={styles.inputs}>
              <View style={styles.keys}>
                {KEY_ROW.map((k) => (
                  <Pressable
                    key={k}
                    accessibilityRole="button"
                    accessibilityLabel={k}
                    disabled={!view.keys}
                    onPress={() => key(k)}
                    style={[styles.key, !view.keys && styles.off]}
                  >
                    <Text style={styles.keyText}>{KEY_LABEL[k]}</Text>
                  </Pressable>
                ))}
              </View>
              <View style={styles.typeRow}>
                <TextInput
                  value={typed}
                  onChangeText={setTyped}
                  editable={view.keys}
                  placeholder="Type to send"
                  placeholderTextColor={colors.muted}
                  autoCapitalize="none"
                  autoCorrect={false}
                  spellCheck={false}
                  style={[styles.field, !view.keys && styles.off]}
                />
                <Pressable
                  accessibilityRole="button"
                  accessibilityLabel="Send the typed text"
                  disabled={!view.keys || !typed}
                  onPress={sendTyped}
                  style={[styles.small, (!view.keys || !typed) && styles.off]}
                >
                  <Text style={styles.keyText}>Send</Text>
                </Pressable>
              </View>
            </View>
          )}
        </>
      )}
    </KeyboardAvoidingView>
  );
}

function Centered({ children }: { children: React.ReactNode }) {
  return <View style={styles.center}>{children}</View>;
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  head: { flexDirection: 'row', alignItems: 'center', gap: 12, paddingHorizontal: 10 },
  back: { minWidth: 40, height: 40, alignItems: 'center', justifyContent: 'center' },
  backText: { color: colors.accent, fontSize: 16 },
  title: { color: colors.text, fontSize: 17, fontWeight: '600', flexShrink: 1 },
  spacer: { flex: 1 },
  error: { color: colors.danger, fontSize: 14, paddingHorizontal: 12, paddingTop: 4 },
  center: { flex: 1, alignItems: 'center', justifyContent: 'center', padding: 16 },
  note: { color: colors.muted, fontSize: 15 },
  detail: { maxHeight: '35%', flexGrow: 0, marginHorizontal: 10, marginTop: 6, borderRadius: 6, backgroundColor: colors.panel },
  detailInner: { padding: 10, gap: 4 },
  reason: { color: colors.text, fontSize: 15 },
  where: { color: colors.muted, fontSize: 13 },
  mono: { fontFamily: MONO, color: colors.text, fontSize: 13 },
  command: { backgroundColor: colors.panel2, padding: 6, borderRadius: 4 },
  marker: { color: colors.superAmber, fontSize: 13, fontWeight: '600', paddingHorizontal: 12, paddingTop: 4 },
  state: { color: colors.muted, fontSize: 13, paddingHorizontal: 12, paddingTop: 4 },
  term: { flex: 1, marginTop: 6 },
  button: { minHeight: 48, justifyContent: 'center', alignItems: 'center', paddingHorizontal: 20, borderRadius: 8, backgroundColor: colors.accent },
  buttonText: { color: colors.bg, fontSize: 16, fontWeight: '600' },
  run: { margin: 10 },
  off: { opacity: 0.4 },
  inputs: { padding: 8, gap: 6 },
  keys: { flexDirection: 'row', flexWrap: 'wrap', gap: 6 },
  key: { minWidth: 44, minHeight: 40, paddingHorizontal: 8, alignItems: 'center', justifyContent: 'center', borderRadius: 6, backgroundColor: colors.panel2, borderWidth: 1, borderColor: colors.border },
  keyText: { color: colors.text, fontSize: 15 },
  typeRow: { flexDirection: 'row', gap: 6, alignItems: 'center' },
  field: { flex: 1, minHeight: 40, color: colors.text, fontFamily: MONO, backgroundColor: colors.panel, borderRadius: 6, borderWidth: 1, borderColor: colors.border, paddingHorizontal: 8 },
  small: { minHeight: 40, paddingHorizontal: 12, justifyContent: 'center', alignItems: 'center', borderRadius: 6, backgroundColor: colors.panel2, borderWidth: 1, borderColor: colors.border },
  closeText: { color: colors.danger, fontSize: 15, fontWeight: '600' },
});
