import { MaterialCommunityIcons } from '@expo/vector-icons';
import { useFocusEffect, useRouter } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { FlatList, Modal, Pressable, StyleSheet, Text, View } from 'react-native';
import { CastButton } from 'react-native-google-cast';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { useCast } from '@/cast/useCast';
import { canPush, enableNotify, notifyList } from '@/usePush';
import { useReach } from '@/reach';
import { superColor } from '@/superColor';
import { badgeText, followCounts, useCounts } from '@/stores/counts';
import { followSuperStatus, useSuperStatus } from '@/stores/superStatus';
import { useUi } from '@/stores/ui';
import { useWorkflows } from '@/stores/workflows';
import { colors } from '@/theme';

type IconName = React.ComponentProps<typeof MaterialCommunityIcons>['name'];

function Chip(props: {
  label: string;
  icon: IconName;
  onPress: () => void;
  background?: string;
  color?: string;
  badge?: string;
  dot?: boolean;
  /** What the chip opens is open now: a white ring around it. Left out for a chip that toggles nothing. */
  on?: boolean;
}) {
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={props.label}
      accessibilityState={props.on === undefined ? undefined : { expanded: props.on }}
      onPress={props.onPress}
      style={[styles.chip, { backgroundColor: props.background ?? colors.panel2 }, props.on && styles.chipOn]}
    >
      <MaterialCommunityIcons name={props.icon} size={22} color={props.color ?? colors.text} />
      {!!props.badge && (
        <View style={styles.badge}>
          <Text style={styles.badgeText}>{props.badge}</Text>
        </View>
      )}
      {props.dot && <View style={styles.dot} />}
    </Pressable>
  );
}

export function TopBar() {
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const [listOpen, setListOpen] = useState(false);
  const { list, slug, load, pick } = useWorkflows();
  const { proposals, tickets, filesNew } = useCounts();
  const superState = useSuperStatus();
  const { superOpen, toggleSuper } = useUi();
  const unreachable = useReach((s) => s.unreachable);
  const cast = useCast();
  const [notifyOn, setNotifyOn] = useState<string[]>([]);
  const [notifyNotice, setNotifyNotice] = useState<string | null>(null);
  const pushOk = canPush();

  useEffect(() => {
    if (!listOpen || !pushOk) return;
    setNotifyNotice(null);
    notifyList().then(setNotifyOn, () => {});
  }, [listOpen, pushOk]);

  const toggleNotify = async (workflow: string) => {
    const want = !notifyOn.includes(workflow);
    try {
      const res = await enableNotify(workflow, want);
      setNotifyNotice(res.notice);
      setNotifyOn((on) => (res.on ? [...on.filter((s) => s !== workflow), workflow] : on.filter((s) => s !== workflow)));
    } catch (e) {
      setNotifyNotice(e instanceof Error ? e.message : 'Could not change notifications');
    }
  };

  // Only while the home screen is shown: under Proposals, Tickets, Files or a command it polls nothing.
  useFocusEffect(
    useCallback(() => {
      void load();
      const stopSuper = followSuperStatus();
      const stopCounts = followCounts();
      return () => {
        stopSuper();
        stopCounts();
      };
    }, [load]),
  );

  const current = list.find((w) => w.slug === slug);
  const color = superColor(superState, superOpen);
  const superLabel = !superState.running ? 'Super-operator, stopped' : superState.dogs ? 'Super-operator, dogs out' : 'Super-operator, running';

  return (
    <View style={[styles.wrap, { paddingTop: insets.top + 6 }]}>
      <View style={styles.bar}>
        <Pressable
          accessibilityRole="button"
          accessibilityLabel={`Workflow: ${current?.name ?? 'none'}. Change workflow`}
          onPress={() => {
            void load();
            setListOpen(true);
          }}
          style={styles.picker}
        >
          <Text style={styles.pickerText} numberOfLines={1} ellipsizeMode="tail">
            {current?.name ?? 'No workflow'}
          </Text>
          <MaterialCommunityIcons name="chevron-down" size={20} color={colors.muted} />
        </Pressable>
        <View style={styles.chips}>
          {cast.available && (
            <View style={[styles.chip, { backgroundColor: cast.casting ? colors.accent : colors.panel2 }]}>
              <CastButton
                accessibilityLabel={cast.casting ? 'Casting to a TV' : 'Cast to a TV'}
                style={styles.castButton}
                tintColor={cast.casting ? colors.bg : colors.text}
              />
            </View>
          )}
          <Chip label={superLabel} icon="robot" onPress={toggleSuper} background={color.chip} color={color.icon} on={superOpen} />
          <Chip
            label={`Proposals, ${proposals} waiting`}
            icon="lightbulb-on-outline"
            badge={badgeText(proposals)}
            onPress={() => router.push('/proposals')}
          />
          <Chip
            label={`Tickets, ${tickets} open`}
            icon="ticket-outline"
            badge={badgeText(tickets)}
            onPress={() => router.push('/tickets')}
          />
          <Chip
            label={filesNew ? 'Files, something new' : 'Files'}
            icon="file-document-outline"
            dot={filesNew}
            onPress={() => router.push('/files')}
          />
          <Chip label="Settings" icon="cog-outline" onPress={() => router.push('/settings')} />
        </View>
      </View>
      {unreachable && (
        <Text style={styles.unreachable} accessibilityRole="alert">
          Cannot reach TeamAI, retrying
        </Text>
      )}
      <Modal transparent animationType="fade" visible={listOpen} onRequestClose={() => setListOpen(false)}>
        <Pressable style={styles.backdrop} accessibilityLabel="Close the workflow list" onPress={() => setListOpen(false)}>
          <View style={[styles.sheet, { marginTop: insets.top + 56 }]}>
            {!!notifyNotice && (
              <Text style={styles.notice} accessibilityRole="alert">
                {notifyNotice}
              </Text>
            )}
            <FlatList
              data={list}
              keyExtractor={(w) => w.slug}
              ListEmptyComponent={<Text style={styles.empty}>No workflows</Text>}
              renderItem={({ item }) => (
                <Pressable
                  accessibilityRole="button"
                  accessibilityState={{ selected: item.slug === slug }}
                  onPress={() => {
                    void pick(item.slug);
                    setListOpen(false);
                  }}
                  accessibilityLabel={item.waiting_for_you ? `${item.name}, waiting for you` : item.name}
                  style={styles.row}
                >
                  <Text style={[styles.rowText, item.slug === slug && { color: colors.accent }]} numberOfLines={1}>
                    {item.name}
                  </Text>
                  {item.waiting_for_you && <Text style={styles.waitingMark}>waiting for you</Text>}
                  {pushOk && (
                    <Pressable
                      accessibilityRole="switch"
                      accessibilityLabel={`Notify me for ${item.name}`}
                      accessibilityState={{ checked: notifyOn.includes(item.slug) }}
                      onPress={() => void toggleNotify(item.slug)}
                      hitSlop={6}
                      style={styles.bell}
                    >
                      <MaterialCommunityIcons
                        name={notifyOn.includes(item.slug) ? 'bell' : 'bell-outline'}
                        size={22}
                        color={notifyOn.includes(item.slug) ? colors.accent : colors.muted}
                      />
                    </Pressable>
                  )}
                </Pressable>
              )}
            />
          </View>
        </Pressable>
      </Modal>
    </View>
  );
}

const styles = StyleSheet.create({
  wrap: {
    paddingBottom: 6,
    backgroundColor: colors.panel,
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: colors.border,
  },
  bar: { flexDirection: 'row', alignItems: 'center', gap: 8, paddingHorizontal: 10 },
  unreachable: { color: colors.superAmber, fontSize: 13, paddingHorizontal: 10, paddingTop: 4 },
  picker: { flex: 1, minWidth: 0, minHeight: 40, flexDirection: 'row', alignItems: 'center', gap: 2 },
  pickerText: { flexShrink: 1, color: colors.text, fontSize: 16, fontWeight: '600' },
  chips: { flexDirection: 'row', gap: 4 },
  chipOn: { borderWidth: 3, borderColor: '#ffffff' },
  chip: { width: 40, height: 40, borderRadius: 10, alignItems: 'center', justifyContent: 'center' },
  castButton: { width: 40, height: 40 },
  badge: {
    position: 'absolute',
    top: -2,
    right: -2,
    minWidth: 16,
    height: 16,
    paddingHorizontal: 3,
    borderRadius: 8,
    backgroundColor: colors.accent,
    alignItems: 'center',
    justifyContent: 'center',
  },
  badgeText: { color: colors.bg, fontSize: 10, fontWeight: '700' },
  dot: { position: 'absolute', top: 4, right: 4, width: 9, height: 9, borderRadius: 5, backgroundColor: colors.accent },
  backdrop: { flex: 1, backgroundColor: 'rgba(0,0,0,0.5)' },
  sheet: {
    marginHorizontal: 10,
    maxHeight: '60%',
    backgroundColor: colors.panel,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: colors.border,
  },
  row: { minHeight: 48, paddingHorizontal: 16, flexDirection: 'row', alignItems: 'center', gap: 8 },
  rowText: { flex: 1, color: colors.text, fontSize: 16 },
  waitingMark: {
    backgroundColor: colors.superAmber,
    color: colors.bg,
    fontSize: 11,
    fontWeight: '700',
    borderRadius: 9,
    overflow: 'hidden',
    paddingHorizontal: 8,
    paddingVertical: 2,
  },
  empty: { color: colors.muted, padding: 16 },
  notice: { color: colors.superAmber, fontSize: 13, paddingHorizontal: 16, paddingTop: 10 },
  bell: { width: 40, height: 40, alignItems: 'center', justifyContent: 'center' },
});
