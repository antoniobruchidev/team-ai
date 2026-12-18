import { useFocusEffect, useIsFocused } from 'expo-router';
import { useCallback } from 'react';
import { View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { OperatorPane } from '@/OperatorPane';
import { SuperPane } from '@/SuperPane';
import { useSuperStatus } from '@/stores/superStatus';
import { cardKind } from '@/waits';
import { current, useWaits } from '@/stores/waits';
import { useUi } from '@/stores/ui';
import { voiceTarget } from '@/superPane';
import { TopBar } from '@/TopBar';
import { WaitCard } from '@/WaitCard';
import { WaitStrip } from '@/WaitStrip';
import { useWorkflows } from '@/stores/workflows';
import { colors } from '@/theme';
import { ReviewSheet } from '@/voice/ReviewSheet';
import { RecordButton } from '@/voice/RecordButton';

export default function Index() {
  const slug = useWorkflows((s) => s.slug);
  const superOpen = useUi((s) => s.superOpen);
  const superRunning = useSuperStatus((s) => s.running);
  const answering = useWaits((s) => {
    const w = current(s);
    const k = w && !s.aside ? cardKind(w) : null;
    return k === 'text' || k === 'json';
  });
  const insets = useSafeAreaInsets();
  // The panes' terminals and the Operator's poll run only while this screen is shown. The review sheet
  // stays: a heard text waiting for Send survives a visit to another screen.
  const focused = useIsFocused();
  // Coming back to this screen any way brings a waiting card up; staying here keeps Aside.
  useFocusEffect(useCallback(() => useWaits.getState().reveal(), []));
  return (
    <View style={{ flex: 1, backgroundColor: colors.bg, paddingBottom: insets.bottom }}>
      <TopBar />
      <View style={{ flex: 85 }}>
        {focused && <OperatorPane key={slug ?? ''} slug={slug} />}
        {focused && <SuperPane />}
        <WaitCard />
        <ReviewSheet />
      </View>
      <WaitStrip main />
      <View style={{ flex: 15, alignItems: 'center', justifyContent: 'center' }}>
        <RecordButton target={voiceTarget({ superOpen, running: superRunning, slug, answering })} />
      </View>
    </View>
  );
}
