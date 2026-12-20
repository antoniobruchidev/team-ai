import { useFocusEffect, useLocalSearchParams, useRouter } from 'expo-router';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, KeyboardAvoidingView, Platform, Pressable, ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { api, ApiError } from '@/api';
import { reportFailure } from '@/authSignal';
import { KEY_ROW, keyBytes, keyRowShown, newestRead, safeParam, shellView, utf8, type Handoff, type KeyName, type StateRead } from '@/handed';
import { keyboardBehavior } from '@/keyboardBehavior';
import { latest } from '@/latest';
import { startPolling } from '@/polling';
import { MONO } from '@/mono';
import { colors } from '@/theme';
import { TerminalView, type TerminalViewHandle } from '@/TerminalView';
import { useUnlock } from '@/unlock';
import { straightText } from '@/waits';

const STATE_POLL_MS = 3_000;
/** The backend ignores an Enter that comes too soon after a viewer attached: Run waits this long after
 * the terminal first shows something. */
const RUN_SETTLE_MS = 600;
/** After Run the state is read at once and then this often, for AFTER_RUN_MS. */
const AFTER_RUN_EVERY_MS = 500;
const AFTER_RUN_MS = 3_000;
const KEY_LABEL: Record<KeyName, string> = { Enter: 'Enter', 'Ctrl-C': 'Ctrl-C', Tab: 'Tab', Up: '↑', Down: '↓', Left: '←', Right: '→' };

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
  const params = useLocalSearchParams<{ id: string; slug: string }>();
  // Only what the backend issues: anything else (`..`, `/`, ...) could change the path asked for. A
  // parameter that fails shows "gone", and nothing is requested, opened or asked for.
  const id = safeParam(params.id);
  const slug = safeParam(params.slug);
  // One body per command: Run's once-only guard, the state shown and the key row never carry over to
  // another command if the parameters change under a mounted screen.
  return <ShellBody key={`${slug}/${id}`} id={id} slug={slug} />;
}

function ShellBody({ id, slug }: { id: string | null; slug: string | null }) {
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const bad = !id || !slug;
  const path = bad ? '' : `/api/workflows/${slug}/shell/${id}`;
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
  // How long after Run the read that gave the shown state was made (null: none since Run).
  const [sinceRun, setSinceRun] = useState<number | null>(null);
  const ranAt = useRef<number | null>(null);
  const burst = useRef<ReturnType<typeof setInterval> | null>(null);
  const [typed, setTyped] = useState('');
  const [closing, setClosing] = useState(false);
  const ranOnce = useRef(false);
  const closeInFlight = useRef(false);
  const settle = useRef<ReturnType<typeof setTimeout> | null>(null);
  const term = useRef<TerminalViewHandle>(null);
  const ticket = useRef(latest()).current;
  // Reads of the command and its state are numbered as made; the state shown is the newest read's, kept
  // here even while no command is shown, so a command read that answers late cannot bring back an older one.
  const readSeq = useRef(0);
  const kept = useRef<StateRead | null>(null);
  const mounted = useRef(true);

  const view = shellView({ held, state: detail?.state ?? null, closedCode: bad ? 4404 : closed, ran, ready, sinceRun });

  const unlock = useCallback(async () => {
    if (bad) return;
    if (await ensure('to see this command')) setAsked(true);
  }, [ensure, bad]);

  useEffect(() => {
    void unlock();
  }, [unlock]);

  // An unlock held another way (after a cancelled sheet) counts as asked: the command loads.
  useEffect(() => {
    if (held && !bad) setAsked(true);
  }, [held, bad]);

  /** The state from read number `seq`, made at `made`, unless a newer read is kept already. */
  const took = useCallback((h: Handoff, seq: number, made: number) => {
    const read: StateRead = { seq, made, state: h.state, exit: h.exit };
    if (newestRead(kept.current, read) !== read) return;
    kept.current = read;
    setDetail((d) => (d && d.id === h.id ? { ...d, state: h.state, exit: h.exit } : d));
    setSinceRun(ranAt.current === null ? null : made - ranAt.current);
  }, []);

  /** Reads the state without the unlock: watching must not keep the unlock alive. */
  const readState = useCallback(async (): Promise<Handoff | null> => {
    if (bad) return null;
    const seq = ++readSeq.current;
    const made = Date.now();
    try {
      const h = await api<Handoff>(path);
      if (mounted.current) took(h, seq, made);
      return h;
    } catch (e) {
      reportFailure(e);
      if (isGone(e) && mounted.current) setClosed(4404);
      return null;
    }
  }, [bad, path, took]);

  // The command, read with the unlock. A device the server thinks is locked gets it without the text.
  useEffect(() => {
    if (!asked || !held || bad) {
      if (!held) setDetail(null);
      return;
    }
    const current = ticket();
    const seq = ++readSeq.current;
    const made = Date.now();
    api<Handoff>(path, { unlock: true }).then(
      (h) => {
        if (!current()) return;
        if (h.locked || h.command === null) {
          setDetail(null);
          lapsed();
          return;
        }
        // The text is always taken; the state is the newest read's, this one or a later state read.
        const k = newestRead(kept.current, { seq, made, state: h.state, exit: h.exit });
        kept.current = k;
        setDetail({ ...h, state: k.state, exit: k.exit });
        setSinceRun(ranAt.current === null ? null : k.made - ranAt.current);
        setError('');
      },
      (e) => {
        reportFailure(e);
        if (!current()) return;
        if (isGone(e)) setClosed(4404);
        else setError('Could not load the command, so it cannot be run here.');
      },
    );
  }, [asked, held, bad, path, session, ticket, lapsed]);

  // Its state, read without the unlock. The text read above stays.
  const hasDetail = detail !== null;
  useFocusEffect(
    useCallback(() => {
      if (!hasDetail) return;
      return startPolling(() => void readState(), STATE_POLL_MS);
    }, [hasDetail, readState]),
  );

  // A 4423 whose unlock came back (here or elsewhere): a fresh terminal.
  useEffect(() => {
    if (closed !== 4423 || !held) return;
    setClosed(null);
    setReady(false);
    setSession((n) => n + 1);
  }, [closed, held]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      if (settle.current) clearTimeout(settle.current);
      if (burst.current) clearInterval(burst.current);
    };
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

  /** One Enter, once, and only if the command is still waiting right now. */
  const run = async () => {
    if (ranOnce.current || !view.runEnabled) return;
    ranOnce.current = true;
    const now = await readState();
    if (!mounted.current) return; // left meanwhile: nothing is sent and nothing started
    if (now?.state !== 'waiting') {
      // Changed meanwhile (the state now shows), or could not be checked: nothing is sent.
      if (!now) setError('Could not check the command: try Run again.');
      ranOnce.current = false;
      return;
    }
    setError('');
    ranAt.current = Date.now();
    setSinceRun(null);
    setRan(true);
    term.current?.send(keyBytes('Enter'));
    // Read at once and often for a moment, so the fallback Enter is offered only on a fresh `waiting`.
    void readState();
    const until = Date.now() + AFTER_RUN_MS;
    burst.current = setInterval(() => {
      if (Date.now() > until) {
        if (burst.current) clearInterval(burst.current);
        burst.current = null;
        return;
      }
      void readState();
    }, AFTER_RUN_EVERY_MS);
  };

  const key = (name: KeyName) => {
    if (view.keys) term.current?.send(keyBytes(name));
  };

  const sendTyped = () => {
    if (!view.keys || !typed) return;
    term.current?.send(utf8(Platform.OS === 'ios' ? straightText(typed) : typed));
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
            <Text style={styles.state}>{view.hint ?? detail.state}</Text>
          )}
          <View style={styles.term}>
            <TerminalView key={session} ref={term} path={`/ws/shell/${id}`} unlock input onClosed={onClosed} onScreen={onScreen} />
          </View>
          {view.run ? (
            <Pressable
              accessibilityRole="button"
              accessibilityLabel="Run this command"
              disabled={!view.runEnabled}
              onPress={() => void run()}
              style={[styles.button, styles.run, !view.runEnabled && styles.off]}
            >
              <Text style={styles.buttonText}>{view.runEnabled ? 'Run' : 'Run (waiting for the terminal)'}</Text>
            </Pressable>
          ) : keyRowShown(detail.state) ? (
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
          ) : null}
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
