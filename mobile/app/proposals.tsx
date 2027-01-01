import { useFocusEffect, useRouter } from 'expo-router';
import { useCallback, useRef, useState } from 'react';
import { Alert, FlatList, Pressable, RefreshControl, ScrollView, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { api } from '@/api';
import { reportFailure } from '@/authSignal';
import { latest } from '@/latest';
import { Markdown } from '@/Markdown';
import { clip } from '@/markdown';
import { startPolling } from '@/polling';
import { useUnlock } from '@/unlock';
import { actions, detail, refusalText, rows, sameData, unlockedWhenAsked, type Limits, type Proposal, type Review, type Row } from '@/proposals';
import { loadCounts } from '@/stores/counts';
import { MONO } from '@/mono';
import { colors } from '@/theme';

const POLL_MS = 15_000;

type Verb = 'approve' | 'reject';

export default function ProposalsScreen() {
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const [proposals, setProposals] = useState<Proposal[]>([]);
  const [reviews, setReviews] = useState<Review[] | null>([]);
  const [error, setError] = useState('');
  const [loaded, setLoaded] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [selected, setSelected] = useState<number | null>(null);
  const ticket = useRef(latest()).current;

  const load = useCallback(async () => {
    const current = ticket();
    const [p, r] = await Promise.allSettled([
      api<Proposal[]>('/api/proposals?status=pending'),
      api<Review[]>('/api/super/reviews'),
    ]);
    if (p.status === 'rejected') reportFailure(p.reason);
    if (r.status === 'rejected') reportFailure(r.reason);
    if (!current()) return;
    // The same data again changes nothing, so an open detail is not redrawn at every poll.
    if (p.status === 'fulfilled') {
      const next = Array.isArray(p.value) ? p.value : [];
      setProposals((was) => (sameData(was, next) ? was : next));
      setError('');
    } else {
      setError(refusalText(p.reason));
    }
    // Without the reviews nothing can be decided: the reviewer may hold any of them.
    const nextReviews = r.status === 'fulfilled' && Array.isArray(r.value) ? r.value : null;
    setReviews((was) => (sameData(was, nextReviews) ? was : nextReviews));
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

  const list = rows(proposals, reviews);
  const open = list.find((r) => r.id === selected) ?? null;

  const decided = (id: number) => {
    setProposals((all) => all.filter((p) => p.id !== id));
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
        <Text style={styles.title}>{selected !== null ? `Proposal #${selected}` : 'Proposals'}</Text>
      </View>
      {selected !== null ? (
        <ProposalView key={selected} id={selected} row={open} onDecided={() => decided(selected)} reload={load} />
      ) : (
        <FlatList
          data={list}
          keyExtractor={(r) => String(r.id)}
          contentContainerStyle={styles.list}
          refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => void refresh()} tintColor={colors.accent} />}
          ListHeaderComponent={
            <>
              {!!error && <Text style={styles.error}>{error}</Text>}
              {reviews === null && <Text style={styles.muted}>Could not check the reviewer</Text>}
            </>
          }
          ListEmptyComponent={loaded && !error ? <Text style={styles.muted}>Nothing is waiting for you.</Text> : null}
          renderItem={({ item }) => <Item row={item} onPress={() => setSelected(item.id)} />}
        />
      )}
    </View>
  );
}

function Item({ row, onPress }: { row: Row; onPress: () => void }) {
  return (
    <Pressable accessibilityRole="button" onPress={onPress} style={[styles.item, row.state === 'held' && styles.held]}>
      <Text style={styles.itemTitle}>{row.title}</Text>
      <Text style={styles.text}>{row.summary}</Text>
      <Text style={styles.muted}>{row.workflow}</Text>
      {row.heldText && <Text style={styles.heldText}>{row.heldText}</Text>}
      {row.note && <Text style={styles.note}>{`Reviewer: ${row.note}`}</Text>}
    </Pressable>
  );
}

function ProposalView({ id, row, onDecided, reload }: { id: number; row: Row | null; onDecided: () => void; reload: () => Promise<void> }) {
  const [proposal, setProposal] = useState<Proposal | null>(null);
  const [error, setError] = useState('');
  const [notApplied, setNotApplied] = useState('');
  const [busy, setBusy] = useState(false);
  // undefined while still being read, null when they could not be read.
  const [limits, setLimits] = useState<Limits | null | undefined>(undefined);
  const [refreshing, setRefreshing] = useState(false);
  const inFlight = useRef(false);
  const ticket = useRef(latest()).current;
  // What an open confirmation checks again when it is answered.
  const latestRow = useRef(row);
  const latestProposal = useRef(proposal);
  const latestLimits = useRef(limits);
  latestRow.current = row;
  latestProposal.current = proposal;
  latestLimits.current = limits;

  /** `quiet`: a failure here must not hide the message of the failure that asked for it. */
  const fetchOne = useCallback(
    async (quiet = false) => {
      const current = ticket();
      try {
        const p = await api<Proposal>(`/api/proposals/${id}`);
        if (!current()) return;
        setProposal(p);
        setError((e) => (quiet ? e : ''));
        // A limits proposal is shown beside the limits now, and cannot be approved without them.
        if (p.kind === 'limits' && p.status === 'pending') {
          try {
            const now = await api<Limits>(`/api/workflows/${encodeURIComponent(p.workflow_slug)}/limits`);
            if (current()) setLimits({ budget_usd: now.budget_usd ?? null, ceiling_usd: now.ceiling_usd ?? null });
          } catch (e) {
            reportFailure(e);
            if (current()) setLimits(null);
          }
        }
      } catch (e) {
        reportFailure(e);
        if (current() && !quiet) setError(refusalText(e));
      }
    },
    [id, ticket],
  );

  const pull = async () => {
    setRefreshing(true);
    try {
      await Promise.all([fetchOne(), reload()]);
    } finally {
      setRefreshing(false);
    }
  };

  useFocusEffect(
    useCallback(() => {
      void fetchOne();
    }, [fetchOne]),
  );

  const send = async (verb: Verb) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError('');
    setNotApplied('');
    try {
      const path = `/api/proposals/${id}/${verb}`;
      const after = await unlockedWhenAsked((unlock) => api<Proposal>(path, { method: 'POST', unlock }), useUnlock.getState());
      if (after === null) return; // the password sheet was closed: it still waits
      if (after?.not_applied) {
        // Nothing changed and it is still pending: say why.
        setNotApplied(after.not_applied);
        await fetchOne();
        return;
      }
      onDecided();
    } catch (e) {
      reportFailure(e);
      setError(refusalText(e, 'decision'));
      // It may have been decided elsewhere (409): look again at it and at the list.
      await Promise.all([fetchOne(true), reload()]);
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };

  const ask = (verb: Verb) => {
    if (inFlight.current) return;
    const text = verb === 'approve' ? 'Approve this?' : 'Reject this?';
    Alert.alert(text, undefined, [
      { text: 'Cancel', style: 'cancel' },
      {
        text: verb === 'approve' ? 'Approve' : 'Reject',
        style: verb === 'reject' ? 'destructive' : 'default',
        onPress: () => {
          // Answered later than asked: what is allowed may have changed meanwhile.
          if (!actions(latestRow.current, latestProposal.current, { limits: latestLimits.current })[verb]) {
            setError('This one changed: look again');
            return;
          }
          void send(verb);
        },
      },
    ]);
  };

  const d = proposal ? detail(proposal, { limits }) : null;
  const can = actions(row, proposal, { limits });

  return (
    <ScrollView
      contentContainerStyle={styles.detail}
      refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => void pull()} tintColor={colors.accent} />}
    >
      {!!error && <Text style={styles.error}>{error}</Text>}
      {!!notApplied && <Text style={styles.error}>{notApplied}</Text>}
      {!!can.note && <Text style={styles.heldText}>{can.note}</Text>}
      {row?.note && <Text style={styles.note}>{`Reviewer: ${row.note}`}</Text>}
      {!d && !error && <Text style={styles.muted}>Loading…</Text>}
      {d && (
        <>
          {d.facts.map(({ label, value }) => (
            <View key={label}>
              <Text style={styles.label}>{label}</Text>
              <Text selectable style={styles.text}>
                {clip(value)}
              </Text>
            </View>
          ))}
          {d.markdown.map((m, i) => (
            <Markdown key={i} text={m} />
          ))}
          {d.code.map((c, i) => (
            <View key={i}>
              <Text style={styles.label}>{c.label}</Text>
              <ScrollView horizontal style={styles.codeBox}>
                <Text selectable style={styles.code}>
                  {clip(c.text)}
                </Text>
              </ScrollView>
            </View>
          ))}
        </>
      )}
      {(can.approve || can.reject) && (
        <View style={styles.actions}>
          {can.reject && (
            <Pressable
              accessibilityRole="button"
              accessibilityLabel="Reject"
              disabled={busy}
              onPress={() => ask('reject')}
              style={[styles.button, busy && styles.busy]}
            >
              <Text style={[styles.buttonText, { color: colors.danger }]}>Reject</Text>
            </Pressable>
          )}
          {can.approve && <Pressable
            accessibilityRole="button"
            accessibilityLabel="Approve"
            disabled={busy}
            onPress={() => ask('approve')}
            style={[styles.button, styles.primary, busy && styles.busy]}
          >
            <Text style={[styles.buttonText, { color: colors.bg }]}>Approve</Text>
          </Pressable>}
        </View>
      )}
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
  held: { opacity: 0.7 },
  itemTitle: { color: colors.text, fontSize: 16, fontWeight: '600' },
  text: { color: colors.text, fontSize: 15, lineHeight: 21 },
  muted: { color: colors.muted, fontSize: 13 },
  error: { color: colors.danger, fontSize: 14, marginBottom: 6 },
  heldText: { color: colors.superAmber, fontSize: 13, fontWeight: '600' },
  note: { color: colors.muted, fontSize: 13 },
  detail: { padding: 12, gap: 12 },
  label: { color: colors.muted, fontSize: 12, textTransform: 'uppercase' },
  codeBox: { backgroundColor: colors.panel2, borderRadius: 6, padding: 8, flexGrow: 0 },
  code: { color: colors.text, fontFamily: MONO, fontSize: 13 },
  actions: { flexDirection: 'row', gap: 10, marginTop: 8 },
  button: { flex: 1, minHeight: 48, alignItems: 'center', justifyContent: 'center', borderRadius: 8, backgroundColor: colors.panel2, borderWidth: 1, borderColor: colors.border },
  primary: { backgroundColor: colors.accent, borderColor: colors.accent },
  buttonText: { fontSize: 16, fontWeight: '600' },
  busy: { opacity: 0.5 },
});
