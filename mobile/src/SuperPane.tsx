import { MaterialCommunityIcons } from '@expo/vector-icons';
import { useEffect, useRef, useState } from 'react';
import { Pressable, StyleSheet, Switch, Text, View } from 'react-native';
import { Choices } from '@/Choices';
import { menuSig, reconnected } from '@/operatorPane';
import { useReach } from '@/reach';
import { dogsLabel, dogsSwitch, errorLine, paneBody, staleLock, superView } from '@/superPane';
import { useSuperStatus } from '@/stores/superStatus';
import { useUi } from '@/stores/ui';
import { colors } from '@/theme';
import { TerminalView } from '@/TerminalView';
import { useUnlock } from '@/unlock';
import { useScreenMenu } from '@/useScreenMenu';

/** The super-operator's pane: laid over the Operator's pane (which stays mounted underneath) while
 * the Super chip is on. Its terminal is read-only, with a button per choice of any menu on it. Mounted
 * only while open, so closing it closes the terminal's socket. */
export function SuperPane() {
  const open = useUi((s) => s.superOpen);
  if (!open) return null;
  return <Open />;
}

function Open() {
  const { running, loaded, dogs, dogsBlocked, error, start, stop, setDogs } = useSuperStatus();
  const { held, ensure, lapsed } = useUnlock();
  // A new number mounts a new terminal: its socket carries the unlock held now.
  const [session, setSession] = useState(0);
  const [closed, setClosed] = useState<number | null>(null);
  const view = superView({ open: true, state: running ? 'running' : 'stopped', held });
  const sw = dogsSwitch({ dogs, dogsBlocked });
  const line = errorLine(error);

  // The unlock came back another way (Start): the 4423 is stale, so a fresh terminal replaces the button.
  useEffect(() => {
    if (!staleLock({ closed, held })) return;
    setClosed(null);
    setSession((n) => n + 1);
  }, [closed, held]);
  const body = paneBody({ view, loaded, closed });

  // TeamAI answers again: the terminal's socket may be half-open, so a fresh one replaces it.
  const unreachable = useReach((s) => s.unreachable);
  const { offered, onScreen, reset, answer } = useScreenMenu({ hasMenus: true, running, unreachable });
  const wasUnreachable = useRef(unreachable);
  useEffect(() => {
    if (reconnected(wasUnreachable.current, unreachable)) {
      reset();
      setSession((n) => n + 1);
    }
    wasUnreachable.current = unreachable;
  }, [unreachable]);

  const onClosed = (code: number) => {
    setClosed(code);
    if (code === 4423) lapsed();
  };
  const watch = async () => {
    if (!(await ensure('to watch the super-operator'))) return;
    setClosed(null);
    setSession((n) => n + 1);
  };

  return (
    <View style={styles.pane}>
      <View style={styles.header}>
        <Text style={styles.title}>Super</Text>
        <Text style={styles.dogs}>{dogsLabel(dogs)}</Text>
        <Switch
          accessibilityLabel="Dogs out"
          value={sw.value}
          disabled={sw.disabled || !loaded}
          onValueChange={(on) => void setDogs(on)}
        />
        <View style={styles.spacer} />
        {loaded && (
          <Pressable
            accessibilityRole="button"
            accessibilityLabel={running ? 'Stop super-operator' : 'Start super-operator'}
            onPress={() => void (running ? stop() : start())}
            style={[styles.button, running && styles.stop]}
          >
            <Text style={[styles.buttonText, running && styles.stopText]}>{running ? 'Stop' : 'Start'}</Text>
          </Pressable>
        )}
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Close the super-operator's pane"
          onPress={() => useUi.getState().setSuperOpen(false)}
          style={styles.close}
        >
          <MaterialCommunityIcons name="close" size={24} color={colors.text} />
        </Pressable>
      </View>
      {!!sw.reason && <Text style={styles.note}>{sw.reason}</Text>}
      {!!line && <Text style={styles.error}>{line}</Text>}
      <View style={styles.body}>
        {body === 'loading' ? (
          <Centered text="Loading…" />
        ) : body === 'stopped' ? (
          <Centered text="The super-operator is stopped" />
        ) : body === 'denied' ? (
          <Centered text="This device may not watch the super-operator" />
        ) : body === 'unlock' ? (
          <View style={styles.center}>
            <Pressable accessibilityRole="button" accessibilityLabel="Unlock to watch" onPress={() => void watch()} style={styles.button}>
              <Text style={styles.buttonText}>Unlock to watch</Text>
            </Pressable>
          </View>
        ) : (
          <>
            <TerminalView key={session} path="/ws/super/terminal" unlock onScreen={onScreen} onClosed={onClosed} />
            {/* Keyed by the menu: a new question gets fresh buttons, with no busy state or error line left over. */}
            {offered && <Choices key={menuSig(offered)} target={{ kind: 'super' }} choices={offered} onSent={() => answer(offered)} />}
          </>
        )}
      </View>
    </View>
  );
}

function Centered({ text }: { text: string }) {
  return (
    <View style={styles.center}>
      <Text style={styles.noteCenter}>{text}</Text>
    </View>
  );
}

const styles = StyleSheet.create({
  pane: { position: 'absolute', top: 0, right: 0, bottom: 0, left: 0, backgroundColor: colors.bg },
  header: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 10,
    paddingHorizontal: 12,
    paddingVertical: 8,
    backgroundColor: colors.panel,
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: colors.border,
  },
  title: { color: colors.text, fontSize: 16, fontWeight: '600' },
  dogs: { color: colors.muted, fontSize: 14 },
  spacer: { flex: 1 },
  note: { color: colors.muted, fontSize: 12, paddingHorizontal: 12, paddingTop: 4 },
  error: { color: colors.danger, fontSize: 13, paddingHorizontal: 12, paddingTop: 4 },
  body: { flex: 1 },
  center: { flex: 1, alignItems: 'center', justifyContent: 'center', gap: 10, padding: 16 },
  noteCenter: { color: colors.muted, fontSize: 15 },
  button: { minHeight: 44, justifyContent: 'center', paddingHorizontal: 20, borderRadius: 8, backgroundColor: colors.accent },
  buttonText: { color: colors.bg, fontSize: 16, fontWeight: '600' },
  close: { width: 44, height: 44, alignItems: 'center', justifyContent: 'center' },
  stop: { backgroundColor: colors.panel2 },
  stopText: { color: colors.text },
});
