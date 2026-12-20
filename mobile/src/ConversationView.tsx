import { MaterialCommunityIcons } from '@expo/vector-icons';
import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { FlatList, Pressable, ScrollView, StyleSheet, Text, View, type NativeScrollEvent, type NativeSyntheticEvent } from 'react-native';
import { useStore } from 'zustand';
import { rowOpen, stepOpen, textOpen, type ConversationHandle } from '@/conversation';
import { MAX_TEXT } from '@/markdown';
import { Markdown } from '@/Markdown';
import { MONO } from '@/mono';
import { followAfter, followStart, nearTop, type ListEvent } from '@/sessionView';
import { colors } from '@/theme';
import { stepsLine, troubleLine, type Entry, type Row } from '@/transcript';

/** The list draws new rows in batches: their height is judged once it had time to. */
const SETTLE_MS = 150;
/** After the finger lifts, a list that rolls on says so within this. */
const ROLL_MS = 100;

/** An agent's conversation as native text, newest at the bottom. It re-renders for the conversation only:
 * the handle stays the same for as long as the pane does. */
export const ConversationView = memo(function ConversationView({ conversation }: { conversation: ConversationHandle }) {
  const { store } = conversation;
  const rows = useStore(store, (c) => c.rows);
  const loaded = useStore(store, (c) => c.talk.loaded);
  const list = useRef<FlatList<Row>>(null);
  const [away, setAway] = useState(false);
  // The list is upside down, so its start (offset 0) is the newest entry and its end the oldest.
  const scrolled = useRef({ offset: 0, viewport: 0, content: 0 });

  const settling = useRef<ReturnType<typeof setTimeout> | null>(null);
  const look = useCallback(() => {
    if (settling.current !== null) clearTimeout(settling.current);
    settling.current = setTimeout(() => {
      if (nearTop(scrolled.current)) conversation.askOlder();
    }, SETTLE_MS);
  }, [conversation]);
  // Also when the height stays the same: older steps may all join one line.
  useEffect(look, [look, rows]);
  useEffect(
    () => () => {
      if (settling.current !== null) clearTimeout(settling.current);
    },
    [],
  );

  // At the newest entry the list follows; followAfter() judges every event for that.
  const follow = useRef(followStart);
  const byHand = useRef(false); // the finger is on the list, or the list still rolls from it
  const release = useRef<ReturnType<typeof setTimeout> | null>(null);
  const hand = (on: boolean) => {
    if (release.current !== null) clearTimeout(release.current);
    release.current = null;
    byHand.current = on;
  };
  useEffect(
    () => () => {
      if (release.current !== null) clearTimeout(release.current);
    },
    [],
  );
  const judge = (event: ListEvent) => {
    follow.current = followAfter(follow.current, event);
    setAway(!follow.current.on);
    if (follow.current.toLatest) list.current?.scrollToOffset({ offset: 0, animated: false });
  };

  const onScroll = (e: NativeSyntheticEvent<NativeScrollEvent>) => {
    const { contentOffset, contentSize, layoutMeasurement } = e.nativeEvent;
    scrolled.current = { offset: contentOffset.y, viewport: layoutMeasurement.height, content: contentSize.height };
    judge({ type: 'scroll', offset: contentOffset.y, height: contentSize.height, byHand: byHand.current, at: Date.now() });
    if (nearTop(scrolled.current)) conversation.askOlder();
  };

  const renderItem = useCallback(({ item }: { item: Row }) => <RowView row={item} conversation={conversation} />, [conversation]);
  const top = useMemo(() => <Top conversation={conversation} />, [conversation]);

  return (
    <View style={styles.fill}>
      <FlatList
        ref={list}
        data={rows}
        inverted
        keyboardDismissMode="on-drag"
        keyExtractor={keyOf}
        renderItem={renderItem}
        ListFooterComponent={top}
        contentContainerStyle={styles.content}
        maintainVisibleContentPosition={KEEP_PLACE}
        onScrollBeginDrag={() => hand(true)}
        onScrollEndDrag={(e) => {
          hand(true);
          onScroll(e);
          release.current = setTimeout(() => hand(false), ROLL_MS);
        }}
        onMomentumScrollBegin={() => hand(true)}
        onMomentumScrollEnd={(e) => {
          hand(true);
          onScroll(e);
          hand(false);
        }}
        onScroll={onScroll}
        scrollEventThrottle={16} // from 17 on Android drops events, the last one of a fling too
        onLayout={(e) => {
          scrolled.current.viewport = e.nativeEvent.layout.height;
          look();
        }}
        onContentSizeChange={(_w, height) => {
          scrolled.current.content = height;
          judge({ type: 'content', height, viewport: scrolled.current.viewport, byHand: byHand.current, at: Date.now() });
          look();
        }}
        // On Android a clipped row's text can no longer be selected once it is back.
        removeClippedSubviews={false}
      />
      {rows.length === 0 && (
        <View pointerEvents="none" style={styles.empty}>
          <Text style={styles.emptyText}>{loaded ? 'No messages yet' : 'Loading…'}</Text>
        </View>
      )}
      {away && (
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Jump to the latest"
          onPress={() => {
            hand(false);
            judge({ type: 'latest', at: Date.now() });
          }}
          style={styles.jump}
        >
          <MaterialCommunityIcons name="arrow-down" size={24} color={colors.text} />
        </Pressable>
      )}
    </View>
  );
});

const keyOf = (row: Row) => row.key;
/** What is being read stays in place. Without React Native's own `autoscrollToTopThreshold`: its animated
 * scroll can't be told from the owner's, and on Android it stops halfway when a second entry comes. */
const KEEP_PLACE = { minIndexForVisible: 0 };

/** What stands above the oldest entry; it also keeps that entry clear of the Terminal button. */
function Top({ conversation }: { conversation: ConversationHandle }) {
  const more = useStore(conversation.store, (c) => c.talk.more);
  const trimmed = useStore(conversation.store, (c) => c.talk.trimmed);
  const text = more ? 'Loading…' : trimmed ? 'Earlier messages are no longer shown' : '';
  return <View style={styles.top}>{!!text && <Text style={styles.small}>{text}</Text>}</View>;
}

/** A longer event or note is cut. Every other text is at `MAX_TEXT`, which no ordinary reply reaches. */
const MAX_SMALL = 1000;

const RowView = memo(function RowView({ row, conversation }: { row: Row; conversation: ConversationHandle }) {
  if (row.type === 'steps') return <Steps row={row} conversation={conversation} />;
  return <Message entry={row.entry} conversation={conversation} />;
});

/** Anything but a step. One with a very long text shows its start, and a tap shows all of it. */
function Message({ entry, conversation }: { entry: Entry; conversation: ConversationHandle }) {
  const whole = useStore(conversation.store, (c) => c.open.has(textOpen(entry.id)));
  if (entry.kind === 'step') return null; // never a row of its own
  const { kind, text } = entry;
  const answer = kind === 'question' ? entry.answer : '';
  const small = kind === 'event' || kind === 'note';
  const max = small ? MAX_SMALL : MAX_TEXT;
  const shown = (t: string) => (whole || t.length <= max ? t : `${t.slice(0, max)}…`);
  return (
    <View style={[styles.row, kind === 'owner' && styles.bubble, kind === 'question' && styles.question]}>
      {kind === 'say' ? (
        <Markdown text={shown(text)} whole={text.length > max} />
      ) : (
        <Text selectable={!small} style={small ? styles.small : styles.text}>
          {shown(text)}
        </Text>
      )}
      {!!answer && (
        <Text selectable style={[styles.text, styles.answer]}>
          {shown(answer)}
        </Text>
      )}
      {(text.length > max || answer.length > max) && (
        <Pressable
          accessibilityRole="button"
          accessibilityLabel={whole ? 'Show less' : 'Show all'}
          onPress={() => conversation.toggleText(entry.id)}
          style={styles.more}
        >
          <Text style={styles.moreText}>{whole ? 'Show less' : 'Show all'}</Text>
        </Pressable>
      )}
    </View>
  );
}

function Steps({ row, conversation }: { row: Extract<Row, { type: 'steps' }>; conversation: ConversationHandle }) {
  const open = useStore(conversation.store, (c) => c.open.has(rowOpen(row.key)));
  const line = stepsLine(row.steps);
  const trouble = troubleLine(row.steps);
  const lone = row.steps.length === 1;
  return (
    <View style={styles.steps}>
      <Pressable
        accessibilityRole="button"
        accessibilityLabel={trouble ? `${line} ${trouble}` : line}
        accessibilityState={{ expanded: open }}
        onPress={() => conversation.toggleRow(row)}
        style={styles.line}
      >
        <Chevron open={open} />
        <Text numberOfLines={1} style={styles.lineText}>
          {line}
        </Text>
        {!!trouble && <Text style={styles.failed}>{trouble}</Text>}
      </Pressable>
      {open && (
        <View style={styles.listed}>
          {lone ? (
            <Details step={row.steps[0]!} conversation={conversation} />
          ) : (
            row.steps.map((step) => <Step key={step.id} step={step} conversation={conversation} />)
          )}
        </View>
      )}
    </View>
  );
}

const Step = memo(function Step({ step, conversation }: { step: Entry; conversation: ConversationHandle }) {
  const open = useStore(conversation.store, (c) => c.open.has(stepOpen(step.id)));
  if (step.kind !== 'step') return null;
  const state = step.state === 'done' ? '' : step.state;
  return (
    <View>
      <Pressable
        accessibilityRole="button"
        accessibilityLabel={state ? `${step.title}, ${state}` : step.title}
        accessibilityState={{ expanded: open }}
        onPress={() => conversation.toggleStep(step.id)}
        style={styles.line}
      >
        <Chevron open={open} />
        <Text numberOfLines={2} style={styles.lineText}>
          {step.title}
        </Text>
        {!!state && <Text style={state === 'running' ? styles.running : styles.failed}>{state}</Text>}
      </Pressable>
      {open && <Details step={step} conversation={conversation} />}
    </View>
  );
});

const Chevron = ({ open }: { open: boolean }) => (
  <MaterialCommunityIcons name={open ? 'chevron-down' : 'chevron-right'} size={20} color={colors.muted} />
);

/** An opened step's input and output. They are asked for when it opens, when its state changes, and after
 * every `start`, which may have ended the request before. */
function Details({ step, conversation }: { step: Entry; conversation: ConversationHandle }) {
  const starts = useStore(conversation.store, (c) => c.starts);
  const details = useStore(conversation.store, (c) => c.details.get(step.id));
  const state = step.kind === 'step' ? step.state : '';
  useEffect(() => conversation.askDetails(step.id), [conversation, step.id, state, starts]);
  if (!details) return <Text style={styles.hint}>Loading…</Text>;
  if (details.dropped) return <Text style={styles.hint}>Details no longer kept</Text>;
  if (!details.input && !details.output) return <Text style={styles.hint}>No details</Text>;
  return (
    <View style={styles.details}>
      {!!details.input && <Block name="Input" text={details.input} />}
      {!!details.output && <Block name="Output" text={details.output} />}
    </View>
  );
}

/** Limited in height: the list grows upwards, and a long output would push its own step off the screen. */
const Block = ({ name, text }: { name: string; text: string }) => (
  <View>
    <Text style={styles.blockName}>{name}</Text>
    <ScrollView nestedScrollEnabled persistentScrollbar style={styles.block}>
      <Text selectable style={styles.mono}>
        {text}
      </Text>
    </ScrollView>
  </View>
);

const styles = StyleSheet.create({
  fill: { flex: 1 },
  content: { paddingHorizontal: 12, paddingVertical: 6 },
  row: { marginVertical: 6 },
  text: { color: colors.text, fontSize: 15, lineHeight: 21 },
  bubble: {
    alignSelf: 'flex-end',
    maxWidth: '85%',
    paddingHorizontal: 12,
    paddingVertical: 8,
    borderRadius: 14,
    borderBottomRightRadius: 4,
    backgroundColor: colors.panel2,
    borderWidth: 1,
    borderColor: colors.border,
  },
  small: { color: colors.muted, fontSize: 12, lineHeight: 17, textAlign: 'center' },
  question: { gap: 6, paddingLeft: 10, borderLeftWidth: 3, borderLeftColor: colors.accent },
  answer: { color: colors.accent },
  more: { minHeight: 44, justifyContent: 'center' },
  moreText: { color: colors.accent, fontSize: 14 },
  steps: { marginVertical: 2 },
  line: { minHeight: 44, flexDirection: 'row', alignItems: 'center', gap: 4 },
  lineText: { flexShrink: 1, color: colors.muted, fontSize: 14 },
  failed: { color: colors.danger, fontSize: 14 },
  running: { color: colors.muted, fontSize: 14, fontStyle: 'italic' },
  listed: { marginLeft: 9, paddingLeft: 8, borderLeftWidth: 1, borderLeftColor: colors.border },
  hint: { color: colors.muted, fontSize: 13, paddingVertical: 6 },
  details: { gap: 8, paddingBottom: 8 },
  blockName: { color: colors.muted, fontSize: 12, marginBottom: 2 },
  block: { maxHeight: 220, padding: 8, borderRadius: 6, backgroundColor: colors.panel2 },
  mono: { color: colors.text, fontFamily: MONO, fontSize: 12, lineHeight: 17, paddingBottom: 14 },
  top: { minHeight: 56, justifyContent: 'flex-end', paddingBottom: 6 },
  empty: { position: 'absolute', top: 0, right: 0, bottom: 0, left: 0, alignItems: 'center', justifyContent: 'center' },
  emptyText: { color: colors.muted, fontSize: 15 },
  jump: {
    position: 'absolute',
    right: 12,
    bottom: 12,
    width: 48,
    height: 48,
    borderRadius: 24,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: colors.panel2,
    borderWidth: 1,
    borderColor: colors.border,
  },
});
