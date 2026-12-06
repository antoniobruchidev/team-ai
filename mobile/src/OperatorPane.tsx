import { useEffect, useRef, useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { Choices } from '@/Choices';
import { parseMenu, type MenuChoice } from '@/menu';
import { menuSig, paneState, reconnected, sameMenu, shownMenu } from '@/operatorPane';
import { useReach } from '@/reach';
import { useOperator } from '@/stores/operator';
import { colors } from '@/theme';
import { TerminalView } from '@/TerminalView';

const UNLOCK_MS = 1500;

/** The chosen workflow's Operator: its terminal, read-only, with a button per menu choice. Mount it
 * with `key={slug}` so a switch gives a fresh terminal. */
export function OperatorPane({ slug }: { slug: string | null }) {
  return (
    <View style={styles.fill}>
      <OperatorBody slug={slug} />
    </View>
  );
}

function OperatorBody({ slug }: { slug: string | null }) {
  const { running, loaded, hasMenus, error, start } = useOperator(slug);
  const [menu, setMenu] = useState<MenuChoice[] | null>(null);
  const [answered, setAnswered] = useState<MenuChoice[] | null>(null);
  const [closed, setClosed] = useState<number | null>(null);
  const state = paneState({ slug, loaded, running, error });
  const unreachable = useReach((s) => s.unreachable);
  // A new number mounts a new terminal: once TeamAI answers again, the old socket may be half-open.
  const [term, setTerm] = useState(0);
  const wasUnreachable = useRef(unreachable);
  useEffect(() => {
    if (reconnected(wasUnreachable.current, unreachable)) {
      setMenu(null); // the frozen screen's menu: the new terminal shows what is live
      setAnswered(null);
      setTerm((n) => n + 1);
    }
    wasUnreachable.current = unreachable;
  }, [unreachable]);

  // The same question can be asked twice, so an answered menu is hidden for a short while only.
  useEffect(() => {
    if (!answered) return;
    const id = setTimeout(() => setAnswered(null), UNLOCK_MS);
    return () => clearTimeout(id);
  }, [answered]);

  const onScreen = useRef((lines: string[]) => {
    const next = parseMenu(lines);
    setMenu((old) => (sameMenu(old, next) ? old : next));
    if (!next) setAnswered(null);
  });

  if (state === 'pick') return <Centered text="Pick a workflow" />;
  if (state === 'loading') return <Centered text="Loading…" />;
  if (state === 'stopped') {
    return (
      <View style={styles.center}>
        <Pressable accessibilityRole="button" accessibilityLabel="Start operator" onPress={() => void start()} style={styles.start}>
          <Text style={styles.startText}>Start operator</Text>
        </Pressable>
        {!!error && <Text style={styles.error}>{error}</Text>}
      </View>
    );
  }
  if (closed === 4403) return <Centered text="This device may not watch this session" />;

  const offered = shownMenu({ menu, hasMenus, running, answered, unreachable });
  return (
    <View style={styles.fill}>
      <TerminalView key={term} path={`/ws/operator/${encodeURIComponent(slug!)}/terminal`} onScreen={onScreen.current} onClosed={setClosed} />
      {/* Keyed by the menu: a new question gets fresh buttons, with no busy state or error line left over. */}
      {offered && <Choices key={menuSig(offered)} slug={slug!} choices={offered} onSent={() => setAnswered(offered)} />}
    </View>
  );
}

function Centered({ text }: { text: string }) {
  return (
    <View style={styles.center}>
      <Text style={styles.note}>{text}</Text>
    </View>
  );
}

const styles = StyleSheet.create({
  fill: { flex: 1, backgroundColor: colors.bg },
  center: { flex: 1, alignItems: 'center', justifyContent: 'center', gap: 10, padding: 16, backgroundColor: colors.bg },
  note: { color: colors.muted, fontSize: 15 },
  error: { color: colors.danger, fontSize: 13, textAlign: 'center' },
  start: { minHeight: 44, justifyContent: 'center', paddingHorizontal: 20, borderRadius: 8, backgroundColor: colors.accent },
  startText: { color: colors.bg, fontSize: 16, fontWeight: '600' },
});
