import { useFocusEffect, useRouter } from 'expo-router';
import { useCallback, useRef, useState } from 'react';
import { FlatList, Platform, Pressable, RefreshControl, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { api } from '@/api';
import { reportFailure } from '@/authSignal';
import { keepKnown, merged, visible, type HandedFile, type Handoff, type Item } from '@/handed';
import { latest } from '@/latest';
import { startPolling } from '@/polling';
import { markFilesSeen, useCounts } from '@/stores/counts';
import { useWorkflows } from '@/stores/workflows';
import { colors } from '@/theme';
import { useUnlock } from '@/unlock';

const POLL_MS = 15_000;
const SUPER = 'super';
const MONO = Platform.select({ ios: 'Menlo', default: 'monospace' });

type Lists = { slug: string | null; files: HandedFile[]; commands: Handoff[]; superFiles: HandedFile[]; superCommands: Handoff[] };

const EMPTY: Lists = { slug: null, files: [], commands: [], superFiles: [], superCommands: [] };

const when = (at: number): string => new Date(at * 1000).toLocaleString();

/** What the chosen workflow's Operator and the super-operator handed over: files and shell commands. */
export default function FilesScreen() {
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const slug = useWorkflows((s) => s.slug);
  const held = useUnlock((s) => s.held);
  const [lists, setLists] = useState<Lists>(EMPTY);
  const [error, setError] = useState('');
  const [loaded, setLoaded] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const ticket = useRef(latest()).current;

  /** `withUnlock`: the owner asked (focus, pull), so the held unlock goes with the command lists and their
   * text comes back. A timer tick sends none: watching must not keep the unlock alive. */
  const load = useCallback(
    async (withUnlock: boolean) => {
      const current = ticket();
      const chosen = useWorkflows.getState().slug;
      const unlock = { unlock: withUnlock };
      const [files, commands, superFiles, superCommands] = await Promise.allSettled([
        chosen ? api<HandedFile[]>(`/api/workflows/${encodeURIComponent(chosen)}/files`) : Promise.resolve([]),
        chosen ? api<Handoff[]>(`/api/workflows/${encodeURIComponent(chosen)}/shell`, unlock) : Promise.resolve([]),
        api<HandedFile[]>(`/api/workflows/${SUPER}/files`),
        api<Handoff[]>(`/api/workflows/${SUPER}/shell`, unlock),
      ]);
      const all = [files, commands, superFiles, superCommands];
      const failed = all.find((r) => r.status === 'rejected');
      if (failed) reportFailure((failed as PromiseRejectedResult).reason);
      if (!current()) return;
      const stillHeld = useUnlock.getState().held;
      setLists((was) => {
        const same = was.slug === chosen;
        // A list that failed keeps what it showed for the same workflow.
        const pick = <T,>(r: PromiseSettledResult<T[]>, before: T[]): T[] =>
          r.status === 'fulfilled' && Array.isArray(r.value) ? r.value : same ? before : [];
        const cmds = (r: PromiseSettledResult<Handoff[]>, before: Handoff[]) => keepKnown(pick(r, before), same ? before : [], stillHeld);
        return {
          slug: chosen,
          files: pick(files, was.files),
          commands: cmds(commands, was.commands),
          superFiles: pick(superFiles, was.superFiles),
          superCommands: cmds(superCommands, was.superCommands),
        };
      });
      setError(failed ? 'Could not load everything: pull to try again' : '');
      setLoaded(true);
    },
    [ticket],
  );

  // Polls while the screen is shown; a change of workflow loads again. What is shown counts as seen,
  // and anything the Files dot notices meanwhile is being shown here too.
  useFocusEffect(
    useCallback(() => {
      void markFilesSeen();
      let first = true;
      const stop = startPolling(() => {
        void load(first);
        first = false;
      }, POLL_MS);
      const unseen = useCounts.subscribe((s) => {
        if (s.filesNew) void markFilesSeen();
      });
      return () => {
        stop();
        unseen();
      };
    }, [load, slug]),
  );

  const refresh = async () => {
    setRefreshing(true);
    try {
      await load(true);
    } finally {
      setRefreshing(false);
    }
  };

  const items = merged(lists.files, visible(lists.commands, held), lists.superFiles, visible(lists.superCommands, held));

  const open = (item: Item) => {
    const from = item.from === 'super' ? SUPER : lists.slug;
    if (!from) return;
    if (item.kind === 'file') router.push({ pathname: '/file/[slug]/[id]', params: { slug: from, id: item.id } });
    else router.push({ pathname: '/shell/[id]', params: { id: item.id, slug: from } });
  };

  return (
    <View style={[styles.screen, { paddingTop: insets.top + 6 }]}>
      <View style={styles.head}>
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Back"
          onPress={() => (router.canGoBack() ? router.back() : router.replace('/'))}
          style={styles.back}
        >
          <Text style={styles.backText}>Back</Text>
        </Pressable>
        <Text style={styles.title}>Files</Text>
      </View>
      <FlatList
        data={items}
        keyExtractor={(i) => `${i.from}:${i.kind}:${i.id}`}
        contentContainerStyle={styles.list}
        refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => void refresh()} tintColor={colors.accent} />}
        ListHeaderComponent={error ? <Text style={styles.error}>{error}</Text> : null}
        ListEmptyComponent={loaded && !error ? <Text style={styles.muted}>Nothing was handed to you.</Text> : null}
        renderItem={({ item }) => <Row item={item} onPress={() => open(item)} />}
      />
    </View>
  );
}

function Row({ item, onPress }: { item: Item; onPress: () => void }) {
  const isCommand = item.kind === 'command';
  return (
    <Pressable accessibilityRole="button" onPress={onPress} style={styles.item}>
      <View style={styles.tags}>
        <Text style={[styles.tag, item.from === 'super' && styles.superTag]}>{item.from === 'super' ? 'Super' : 'Operator'}</Text>
        <Text style={styles.tag}>{isCommand ? 'Command' : 'File'}</Text>
        {isCommand && item.state && <Text style={[styles.tag, item.state === 'waiting' && styles.waiting]}>{item.state}</Text>}
      </View>
      <Text numberOfLines={3} style={[styles.itemTitle, isCommand && styles.mono]}>
        {item.title}
      </Text>
      <Text style={styles.muted}>{when(item.at)}</Text>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  head: { flexDirection: 'row', alignItems: 'center', gap: 12, paddingHorizontal: 10 },
  back: { minWidth: 40, height: 40, alignItems: 'center', justifyContent: 'center' },
  backText: { color: colors.accent, fontSize: 16 },
  title: { color: colors.text, fontSize: 18, fontWeight: '600' },
  list: { padding: 12, gap: 8 },
  item: { padding: 12, gap: 4, borderRadius: 8, backgroundColor: colors.panel, borderWidth: 1, borderColor: colors.border },
  tags: { flexDirection: 'row', gap: 6 },
  tag: { color: colors.muted, fontSize: 12, borderWidth: 1, borderColor: colors.border, borderRadius: 4, paddingHorizontal: 5 },
  superTag: { color: colors.superAmber, borderColor: colors.superAmber },
  waiting: { color: colors.accent, borderColor: colors.accent },
  itemTitle: { color: colors.text, fontSize: 16, fontWeight: '600' },
  mono: { fontFamily: MONO, fontWeight: '400', fontSize: 14 },
  muted: { color: colors.muted, fontSize: 13 },
  error: { color: colors.danger, fontSize: 14, marginBottom: 6 },
});
