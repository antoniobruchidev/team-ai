import { useEffect, useMemo, useRef, useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { useStore } from 'zustand';
import { Choices } from '@/Choices';
import { createConversation, readiness } from '@/conversation';
import { ConversationView } from '@/ConversationView';
import type { MenuChoice } from '@/menu';
import { choicesKey, type MenuTarget } from '@/operatorPane';
import { useReach } from '@/reach';
import { layerOf, NOT_YET_MS, stillSince } from '@/sessionView';
import { stateLine } from '@/stateLine';
import { useUi } from '@/stores/ui';
import { TerminalView } from '@/TerminalView';
import { openAsk } from '@/transcript';
import { colors } from '@/theme';

type Props = {
  target: MenuTarget;
  /** A new number opens the terminal and the conversation's socket afresh; what was read stays shown. */
  session: number;
  terminalPath: string;
  transcriptPath: string;
  /** Sends the held shell unlock with both sockets. */
  unlock?: boolean;
  /** The agent's state and whether it waits for the owner, as TeamAI says. */
  state: string;
  waiting: boolean;
  /** From `useScreenMenu`. */
  offered: MenuChoice[] | null;
  question: string | null;
  changedAt: number;
  onScreen: (lines: string[], wrapped?: number[]) => void;
  onUp: (up: boolean) => void;
  onAnswered: (menu: MenuChoice[]) => void;
  /** The terminal ended for good, or the unlock lapsed (4423, from either socket: told once a session). */
  onClosed: (code: number) => void;
};

const TOO_OLD = 'Update TeamAI on your computer to see the conversation here.';
const UNREADABLE = "This agent's conversation can't be read, so here is its terminal.";
/** Its socket ended for another reason. */
const UNAVAILABLE = "The conversation can't be shown here, so this is the terminal";

/** A running agent's session, for the Operator's pane and Super's: its conversation over its live
 * terminal, the button between the two, and a button per choice of a menu. The terminal is never hidden
 * or resized while it is covered, as menus are read off its screen; neither layer is ever remounted by
 * a switch. Mount it anew for another agent. */
export function SessionView(props: Props) {
  const { target, session, terminalPath, transcriptPath, unlock = false, state, waiting, offered, question, changedAt } = props;
  const [conversation] = useState(createConversation);
  const ready = useStore(conversation.store, readiness);
  const view = useUi((s) => s.view[target.kind]);
  const superOpen = useUi((s) => s.superOpen);
  const unreachable = useReach((s) => s.unreachable);

  const onClosed = useRef(props.onClosed);
  useEffect(() => {
    onClosed.current = props.onClosed;
  });
  const lockedIn = useRef(-1); // the session whose lapse was told
  const closed = (code: number) => {
    if (code === 4423) {
      if (lockedIn.current === session) return;
      lockedIn.current = session;
    }
    onClosed.current(code);
  };

  const terminalUp = useRef(false);
  const [tooOldIn, setTooOldIn] = useState(-1); // the session that found TeamAI without conversations
  useEffect(
    () =>
      conversation.connect({ path: transcriptPath, unlock }, (code) => {
        // The terminal's socket works and this one never did, so it isn't the connection.
        if (code === 0 && terminalUp.current && !conversation.store.getState().talk.loaded) setTooOldIn(session);
        if (code === 4423) closed(code); // any other end is the conversation's alone: the terminal shows
      }),
    [conversation, transcriptPath, unlock, session],
  );

  const late = useLate(ready === 'unknown' || ready === 'none');
  const { layer, unavailable, canSwitch } = layerOf({ view, readiness: ready, late });
  const live = useStore(conversation.store, (c) => c.ended === null);
  const why = tooOldIn === session ? TOO_OLD : live ? UNREADABLE : UNAVAILABLE;
  const terminal = layer === 'terminal';
  // A question in a message, not on the screen: gone once it is answered from here or put away.
  const entries = useStore(conversation.store, (c) => c.talk.entries);
  const [doneAsk, setDoneAsk] = useState('');
  const asked = useMemo(() => openAsk(entries), [entries]);
  const ask = layer === 'conversation' && ready === 'ready' && !offered && !unreachable && asked?.id !== doneAsk ? asked : null;
  const show = (next: typeof view) => useUi.getState().setView(target.kind, next);

  // When the terminal's feed came up; null while it is down.
  const [upSince, setUpSince] = useState<number | null>(null);
  const onTop = target.kind === 'super' || !superOpen;
  const [choicesHeight, setChoicesHeight] = useState(0);
  const [lineHeight, setLineHeight] = useState(0);

  return (
    <View style={styles.fill}>
      {/* Shown, it starts under the line and ends above the buttons, which would cover the very question they answer. */}
      <View
        style={[styles.layer, unavailable && { top: lineHeight }, terminal && !!offered && { bottom: choicesHeight }]}
        {...hiddenIf(!terminal)}
      >
        <TerminalView
          key={session}
          path={terminalPath}
          unlock={unlock}
          onScreen={props.onScreen}
          onClosed={closed}
          onUp={(up) => {
            terminalUp.current = up;
            setUpSince(up ? Date.now() : null);
            props.onUp(up);
          }}
        />
      </View>
      <View style={styles.front} pointerEvents="box-none">
        {unavailable && (
          <Text style={styles.unavailable} onLayout={(e) => setLineHeight(e.nativeEvent.layout.height)}>
            {why}
          </Text>
        )}
        {/* Unseen but laid out under the terminal's view, so its scroll place is kept. */}
        <View style={[styles.conversation, terminal && styles.unseen]} {...hiddenIf(terminal)}>
          <ConversationView conversation={conversation} />
          {upSince !== null && !unreachable && (
            <StateLine
              state={state}
              waiting={waiting}
              menu={!!offered}
              changedAt={stillSince(changedAt, upSince)}
              ticking={!terminal && onTop}
              onTerminal={() => show('terminal')}
            />
          )}
        </View>
        {/* Keyed by the menu and its question: a new one gets fresh buttons, with no busy state or error line left over. */}
        {offered && (
          <View style={styles.choices} onLayout={(e) => setChoicesHeight(e.nativeEvent.layout.height)}>
            <Choices
              key={choicesKey(offered, question)}
              target={target}
              choices={offered}
              // With the terminal in front, being told to open it says nothing.
              question={terminal && question === null ? undefined : question}
              onTerminal={() => show('terminal')}
              onSent={() => props.onAnswered(offered)}
            />
          </View>
        )}
        {ask && (
          <View style={styles.choices}>
            <Choices
              key={ask.id}
              target={target}
              choices={ask.options.map((label, i) => ({ key: String(i + 1), label }))}
              question={ask.title}
              onTerminal={() => show('terminal')}
              onSent={() => setDoneAsk(ask.id)}
              onDismiss={() => setDoneAsk(ask.id)}
            />
          </View>
        )}
      </View>
      {canSwitch && (
        <View style={styles.corner} pointerEvents="box-none">
          <SwitchButton label={terminal ? 'Conversation' : 'Terminal'} onPress={() => show(terminal ? 'conversation' : 'terminal')} />
        </View>
      )}
    </View>
  );
}

/** A layer that can't be seen takes no touches and isn't read out (iPhone, Android). */
const hiddenIf = (hidden: boolean) =>
  ({
    pointerEvents: hidden ? 'none' : 'auto',
    accessibilityElementsHidden: hidden,
    importantForAccessibility: hidden ? 'no-hide-descendants' : 'auto',
  }) as const;

/** True once `on` has held for NOT_YET_MS. */
function useLate(on: boolean): boolean {
  const [late, setLate] = useState(false);
  useEffect(() => {
    if (!on) return;
    const id = setTimeout(() => setLate(true), NOT_YET_MS);
    return () => {
      clearTimeout(id);
      setLate(false);
    };
  }, [on]);
  return on && late;
}

function SwitchButton({ label, onPress }: { label: string; onPress: () => void }) {
  return (
    <Pressable accessibilityRole="button" accessibilityLabel={label} onPress={onPress} style={styles.button}>
      <Text style={styles.buttonText}>{label}</Text>
    </Pressable>
  );
}

/** The line under the newest entry. It alone re-renders with the clock, which runs only while a still
 * screen could change what it says and the owner can see it. */
function StateLine(a: {
  state: string;
  waiting: boolean;
  menu: boolean;
  changedAt: number;
  ticking: boolean;
  onTerminal: () => void;
}) {
  const [now, setNow] = useState(Date.now);
  const ticking = a.ticking && (a.state === 'busy' || a.state === 'starting');
  useEffect(() => {
    if (!ticking) return;
    setNow(Date.now());
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [ticking]);
  const line = stateLine({ state: a.state, waiting: a.waiting, menu: a.menu, changedAt: a.changedAt, now });
  if (!line) return null;
  return (
    <View style={styles.state}>
      <Text style={styles.stateText}>{line}</Text>
      {line === 'May be waiting for you' && <SwitchButton label="Terminal" onPress={a.onTerminal} />}
    </View>
  );
}

const styles = StyleSheet.create({
  fill: { flex: 1, backgroundColor: colors.bg },
  layer: { position: 'absolute', top: 0, right: 0, bottom: 0, left: 0 },
  // From the bottom up: if the buttons need more than the pane, the question goes first.
  front: { position: 'absolute', top: 0, right: 0, bottom: 0, left: 0, justifyContent: 'flex-end' },
  conversation: { flex: 1, backgroundColor: colors.bg },
  unseen: { opacity: 0 },
  choices: { flexShrink: 1 },
  unavailable: { color: colors.muted, fontSize: 13, paddingHorizontal: 12, paddingVertical: 6, backgroundColor: colors.panel },
  corner: { position: 'absolute', top: 4, right: 4 },
  button: {
    minHeight: 44,
    justifyContent: 'center',
    paddingHorizontal: 14,
    borderRadius: 8,
    backgroundColor: colors.panel2,
    borderWidth: 1,
    borderColor: colors.border,
  },
  buttonText: { color: colors.text, fontSize: 14 },
  state: { minHeight: 32, flexDirection: 'row', alignItems: 'center', gap: 10, paddingHorizontal: 12, paddingVertical: 4 },
  stateText: { color: colors.muted, fontSize: 13 },
});
