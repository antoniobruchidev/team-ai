import { View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { OperatorPane } from '@/OperatorPane';
import { TopBar } from '@/TopBar';
import { useWorkflows } from '@/stores/workflows';
import { colors } from '@/theme';
import { RecordButton } from '@/voice/RecordButton';

export default function Index() {
  const slug = useWorkflows((s) => s.slug);
  const insets = useSafeAreaInsets();
  return (
    <View style={{ flex: 1, backgroundColor: colors.bg, paddingBottom: insets.bottom }}>
      <TopBar />
      <View style={{ flex: 85 }}>
        <OperatorPane key={slug ?? ''} slug={slug} />
      </View>
      <View style={{ flex: 15, alignItems: 'center', justifyContent: 'center' }}>
        <RecordButton target={slug ? { kind: 'operator', slug } : null} />
      </View>
    </View>
  );
}
