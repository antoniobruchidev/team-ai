import { useEffect, useRef, useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { paneState, reconnected } from '@/operatorPane';
import { useReach } from '@/reach';
import { SessionView } from '@/SessionView';
import { useOperator } from '@/stores/operator';
import { colors } from '@/theme';
import { useScreenMenu } from '@/useScreenMenu';

/** The chosen workflow's Operator: its conversation and its terminal, read-only, with a button per
 * menu choice. Mount it with `key={slug}` so a switch gives a fresh session. */
export function OperatorPane({ slug }: { slug: string | null }) {
  return (
    <View style={styles.fill}>
      <OperatorBody slug={slug} />
    </View>
  );
}

function OperatorBody({ slug }: { slug: string | null }) {
  const { running, loaded, state: agentState, waiting, hasMenus, error, start } = useOperator(slug);
  const [closed, setClosed] = useState<number | null>(null);
  const state = paneState({ slug, loaded, running, error });
  const unreachable = useReach((s) => s.unreachable);
  const { offered, question, changedAt, onScreen, reset, answer } = useScreenMenu({ hasMenus, running, unreachable });
  // A new number opens both sockets afresh: once TeamAI answers again, the old ones may be half-open.
  const [session, setSession] = useState(0);
  const wasUnreachable = useRef(unreachable);
  useEffect(() => {
    if (reconnected(wasUnreachable.current, unreachable)) {
      reset(); // the frozen screen's menu: the new terminal shows what is live
      setSession((n) => n + 1);
    }
    wasUnreachable.current = unreachable;
  }, [unreachable]);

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

  const path = `/ws/operator/${encodeURIComponent(slug!)}`;
  return (
    <SessionView
      target={{ kind: 'operator', slug: slug! }}
      session={session}
      terminalPath={`${path}/terminal`}
      transcriptPath={`${path}/transcript`}
      state={agentState}
      waiting={waiting}
      offered={offered}
      question={question}
      changedAt={changedAt}
      onScreen={onScreen}
      onAnswered={answer}
      onClosed={setClosed}
    />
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
