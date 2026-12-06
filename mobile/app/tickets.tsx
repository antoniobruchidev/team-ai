import { useFocusEffect, useRouter } from 'expo-router';
import { useCallback, useRef, useState } from 'react';
import {
  Alert,
  FlatList,
  KeyboardAvoidingView,
  Modal,
  Platform,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { api } from '@/api';
import { reportFailure } from '@/authSignal';
import { keyboardBehavior } from '@/keyboardBehavior';
import { latest } from '@/latest';
import { Markdown } from '@/Markdown';
import { startPolling } from '@/polling';
import { sameData } from '@/proposals';
import { loadCounts } from '@/stores/counts';
import { colors } from '@/theme';
import { actions, closedNote, dismissReason, meta, noteText, NOTES_MAX, openTickets, refusalText, settleRemoved, sheetAfter, ticketTitle, type Ticket } from '@/tickets';

const POLL_MS = 15_000;

export default function TicketsScreen() {
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const [tickets, setTickets] = useState<Ticket[]>([]);
  const [error, setError] = useState('');
  const [loaded, setLoaded] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [selected, setSelected] = useState<number | null>(null);
  const ticket = useRef(latest()).current;
  // Ids dismissed or returned here: a load already in flight may still list them.
  const removed = useRef<Set<number>>(new Set());

  const load = useCallback(async () => {
    const current = ticket();
    try {
      const all = await api<Ticket[]>('/api/tickets');
      if (!current()) return;
      const settled = settleRemoved(openTickets(all), removed.current);
      removed.current = settled.removed;
      const next = settled.list;
      // The same data again changes nothing, so an open detail is not redrawn at every poll.
      setTickets((was) => (sameData(was, next) ? was : next));
      setError('');
    } catch (e) {
      reportFailure(e);
      if (!current()) return;
      setError(refusalText(e));
    }
    setLoaded(true);
  }, [ticket]);

  useFocusEffect(useCallback(() => startPolling(() => void load(), POLL_MS), [load]));

  const refresh = async () => {
    setRefreshing(true);
    try {
      await load();
    } finally {
      setRefreshing(false);
    }
  };

  const open = tickets.find((t) => t.id === selected) ?? null;

  const done = (id: number) => {
    removed.current.add(id);
    setTickets((all) => all.filter((t) => t.id !== id));
    setSelected(null);
    void loadCounts();
  };

  return (
    <View style={[styles.screen, { paddingTop: insets.top + 6 }]}>
      <View style={styles.head}>
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Back"
          onPress={() => (selected !== null ? setSelected(null) : router.canGoBack() ? router.back() : router.replace('/'))}
          style={styles.back}
        >
          <Text style={styles.backText}>Back</Text>
        </Pressable>
        <Text style={styles.title}>{selected !== null ? `Ticket #${selected}` : 'Tickets'}</Text>
      </View>
      {selected !== null ? (
        <TicketView key={selected} id={selected} row={open} onDone={() => done(selected)} reload={load} />
      ) : (
        <FlatList
          data={tickets}
          keyExtractor={(t) => String(t.id)}
          contentContainerStyle={styles.list}
          refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => void refresh()} tintColor={colors.accent} />}
          ListHeaderComponent={!!error ? <Text style={styles.error}>{error}</Text> : null}
          ListEmptyComponent={loaded && !error ? <Text style={styles.muted}>No open tickets.</Text> : null}
          renderItem={({ item }) => (
            <Pressable accessibilityRole="button" onPress={() => setSelected(item.id)} style={styles.item}>
              <Text style={styles.itemTitle} numberOfLines={2}>
                {ticketTitle(item)}
              </Text>
              <Text style={styles.muted} numberOfLines={1}>
                {meta(item)}</Text>
            </Pressable>
          )}
        />
      )}
    </View>
  );
}

function TicketView({ id, row, onDone, reload }: { id: number; row: Ticket | null; onDone: () => void; reload: () => Promise<void> }) {
  const [full, setFull] = useState<Ticket | null>(null);
  const [error, setError] = useState('');
  // The Return sheet's own send error: no other failure shows in it.
  const [sheetError, setSheetError] = useState('');
  const [busy, setBusy] = useState(false);
  const [returning, setReturning] = useState(false);
  const [note, setNote] = useState('');
  const inFlight = useRef(false);
  const ticket = useRef(latest()).current;
  // What an open dialog checks again when it is answered: the polled row. A ticket that left the
  // polled list of open tickets is not open, whatever the detail fetched earlier says.
  const latestRow = useRef(row);
  latestRow.current = row;

  const fetchOne = useCallback(async () => {
    const current = ticket();
    try {
      const t = await api<Ticket>(`/api/tickets/${id}`);
      if (current()) setFull(t);
    } catch (e) {
      reportFailure(e);
      if (current()) setError(refusalText(e));
    }
  }, [id, ticket]);

  useFocusEffect(
    useCallback(() => {
      void fetchOne();
    }, [fetchOne]),
  );

  const send = async (path: 'dismiss' | 'return', json: Record<string, string>): Promise<boolean> => {
    if (inFlight.current) return false;
    inFlight.current = true;
    setBusy(true);
    // A return's failure shows in its sheet, which stays open; a dismiss's on the ticket.
    const shown = path === 'return' ? setSheetError : setError;
    setError('');
    setSheetError('');
    try {
      await api<Ticket>(`/api/tickets/${id}/${path}`, { method: 'POST', json });
      onDone();
      return true;
    } catch (e) {
      reportFailure(e);
      shown(refusalText(e, 'decision'));
      // It may have been dealt with elsewhere (409): look again at it and at the list.
      await Promise.all([fetchOne(), reload()]);
      return false;
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };

  const changed = () => {
    setReturning(false);
    setError('This one changed: look again');
    void fetchOne();
  };

  const askDismiss = () => {
    if (inFlight.current) return;
    Alert.alert('Dismiss this ticket?', undefined, [
      { text: 'Cancel', style: 'cancel' },
      {
        text: 'Dismiss',
        style: 'destructive',
        onPress: () => {
          if (inFlight.current) return;
          // Answered later than asked: it may not be open any more.
          if (!actions(latestRow.current).dismiss) return changed();
          void send('dismiss', { reason: dismissReason });
        },
      },
    ]);
  };

  const sendNote = () => {
    const text = noteText(note);
    if (text === null || inFlight.current) return;
    if (!actions(latestRow.current).return) return changed();
    void send('return', { notes: text }).then((sent) => {
      const after = sheetAfter(sent, text);
      setReturning(after.open);
      setNote(after.note);
    });
  };

  const shown = full ?? row;
  const can = actions(row);
  const closed = closedNote(row);

  return (
    <ScrollView contentContainerStyle={styles.detail} keyboardShouldPersistTaps="handled">
      {!!error && <Text style={styles.error}>{error}</Text>}
      {!!closed && <Text style={styles.error}>{closed}</Text>}
      {!shown && !error && <Text style={styles.muted}>Loading…</Text>}
      {shown && (
        <>
          <Text style={styles.itemTitle}>{ticketTitle(shown)}</Text>
          <Text style={styles.muted}>{meta(shown)}</Text>
        </>
      )}
      {full && <Markdown text={full.body ?? ''} />}
      {(can.dismiss || can.return) && (
        <View style={styles.actions}>
          {can.dismiss && (
            <Pressable accessibilityRole="button" accessibilityLabel="Dismiss" disabled={busy} onPress={askDismiss} style={[styles.button, busy && styles.busy]}>
              <Text style={[styles.buttonText, { color: colors.danger }]}>Dismiss</Text>
            </Pressable>
          )}
          {can.return && (
            <Pressable
              accessibilityRole="button"
              accessibilityLabel="Return"
              disabled={busy}
              onPress={() => {
                setSheetError('');
                setReturning(true);
              }}
              style={[styles.button, styles.primary, busy && styles.busy]}
            >
              <Text style={[styles.buttonText, { color: colors.bg }]}>Return</Text>
            </Pressable>
          )}
        </View>
      )}
      <Text style={styles.muted}>More on the desktop</Text>
      <Modal transparent animationType="fade" visible={returning} onRequestClose={() => !busy && setReturning(false)}>
        <KeyboardAvoidingView style={styles.backdrop} behavior={keyboardBehavior(Platform.OS)}>
          <View style={styles.card}>
            <Text style={styles.itemTitle}>Return to the Operator</Text>
            <Text style={styles.muted}>Say what it should do about this.</Text>
            {!!sheetError && <Text style={styles.error}>{sheetError}</Text>}
            <TextInput
              style={styles.input}
              value={note}
              onChangeText={setNote}
              multiline
              autoFocus
              maxLength={NOTES_MAX}
              placeholder="Note"
              placeholderTextColor={colors.muted}
              accessibilityLabel="Note"
              textAlignVertical="top"
            />
            <View style={styles.row}>
              <Pressable
                accessibilityRole="button"
                accessibilityLabel="Cancel"
                accessibilityState={{ disabled: busy }}
                disabled={busy}
                onPress={() => setReturning(false)}
                style={[styles.sheetButton, busy && styles.busy]}
              >
                <Text style={styles.buttonText}>Cancel</Text>
              </Pressable>
              <Pressable
                accessibilityRole="button"
                accessibilityLabel="Return"
                accessibilityState={{ disabled: busy || noteText(note) === null }}
                disabled={busy || noteText(note) === null}
                onPress={sendNote}
                style={[styles.sheetButton, styles.primary, (busy || noteText(note) === null) && styles.busy]}
              >
                <Text style={[styles.buttonText, { color: colors.bg }]}>Return</Text>
              </Pressable>
            </View>
          </View>
        </KeyboardAvoidingView>
      </Modal>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  head: { flexDirection: 'row', alignItems: 'center', gap: 12, paddingHorizontal: 10 },
  back: { minWidth: 40, height: 40, alignItems: 'center', justifyContent: 'center' },
  backText: { color: colors.accent, fontSize: 16 },
  title: { color: colors.text, fontSize: 18, fontWeight: '600' },
  list: { padding: 12, gap: 8 },
  item: { padding: 12, gap: 3, borderRadius: 8, backgroundColor: colors.panel, borderWidth: 1, borderColor: colors.border },
  itemTitle: { color: colors.text, fontSize: 16, fontWeight: '600' },
  muted: { color: colors.muted, fontSize: 13 },
  error: { color: colors.danger, fontSize: 14, marginBottom: 6 },
  detail: { padding: 12, gap: 12 },
  actions: { flexDirection: 'row', gap: 10, marginTop: 8 },
  button: { flex: 1, minHeight: 48, alignItems: 'center', justifyContent: 'center', borderRadius: 8, backgroundColor: colors.panel2, borderWidth: 1, borderColor: colors.border },
  primary: { backgroundColor: colors.accent, borderColor: colors.accent },
  buttonText: { color: colors.text, fontSize: 16, fontWeight: '600' },
  busy: { opacity: 0.5 },
  backdrop: { flex: 1, backgroundColor: 'rgba(0,0,0,0.6)', justifyContent: 'center', padding: 24 },
  card: { backgroundColor: colors.panel, borderRadius: 12, borderWidth: 1, borderColor: colors.border, padding: 16, gap: 10 },
  input: { minHeight: 120, maxHeight: 240, backgroundColor: colors.bg, borderColor: colors.border, borderWidth: 1, borderRadius: 8, color: colors.text, fontSize: 16, paddingHorizontal: 12, paddingVertical: 10 },
  row: { flexDirection: 'row', justifyContent: 'flex-end', gap: 10 },
  sheetButton: { minWidth: 88, minHeight: 44, alignItems: 'center', justifyContent: 'center', borderRadius: 8, backgroundColor: colors.panel2, paddingHorizontal: 14 },
});
