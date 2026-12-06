import { View } from 'react-native';
import { TopBar } from '@/TopBar';
import { colors } from '@/theme';

export default function Index() {
  return (
    <View style={{ flex: 1, backgroundColor: colors.bg }}>
      <TopBar />
    </View>
  );
}
