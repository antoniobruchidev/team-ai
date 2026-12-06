import { CameraView, useCameraPermissions } from 'expo-camera';
import { useEffect, useRef, useState } from 'react';
import { Pressable, Text, TextInput, View } from 'react-native';
import { isRepeatScan, linkProblem, pair, pairOutcome, parseConnectLink } from '@/connectLink';
import { colors } from '@/theme';

export default function SignIn() {
  const [permission, requestPermission] = useCameraPermissions();
  const [text, setText] = useState('');
  const [problem, setProblem] = useState<string | null>(null);
  const [connecting, setConnecting] = useState(false);
  const busy = useRef(false);

  useEffect(() => {
    if (permission && !permission.granted && permission.canAskAgain) void requestPermission();
  }, [permission?.status]); // eslint-disable-line react-hooks/exhaustive-deps

  const lastTried = useRef<string | null>(null);

  const fail = (message: string) => {
    busy.current = false;
    setConnecting(false);
    setText(''); // the field may hold the token
    setProblem(message);
  };

  // Scanning stops after the first valid link: `busy` stays set while an attempt runs.
  const connect = async (raw: string, scanned = false) => {
    if (busy.current) return;
    if (scanned && isRepeatScan(lastTried.current, raw)) return;
    lastTried.current = raw;
    const bad = linkProblem(raw);
    const link = parseConnectLink(raw);
    if (bad || !link) return setProblem(bad ?? 'This is not a TeamAI connect link');
    busy.current = true;
    setConnecting(true);
    setProblem(null);
    try {
      const outcome = pairOutcome(await pair(link));
      if (outcome) fail(outcome.problem); // otherwise the root layout notices the saved session and moves on
    } catch {
      fail('Could not sign in with this link. Show a new Connect phone code and try again.');
    }
  };

  const scanning = permission?.granted && !connecting;
  return (
    <View style={{ flex: 1, backgroundColor: colors.bg, padding: 24, justifyContent: 'center' }}>
      <Text style={{ color: colors.text, fontSize: 22, fontWeight: '600' }}>Connect to TeamAI</Text>
      <Text style={{ color: colors.muted, marginTop: 8 }}>
        Scan the Connect phone code on your computer, or paste the link.
      </Text>
      {scanning && (
        <CameraView
          style={{ height: 280, marginTop: 16, borderRadius: 8, overflow: 'hidden' }}
          barcodeScannerSettings={{ barcodeTypes: ['qr'] }}
          onBarcodeScanned={({ data }) => void connect(data, true)}
        />
      )}
      {permission && !permission.granted && (
        <View style={{ marginTop: 16 }}>
          <Text style={{ color: colors.muted }}>
            The camera is not allowed, so the code cannot be scanned. Paste the link below instead.
          </Text>
          {permission.canAskAgain && (
            <Pressable onPress={() => void requestPermission()} style={{ paddingVertical: 8 }}>
              <Text style={{ color: colors.accent }}>Allow the camera</Text>
            </Pressable>
          )}
        </View>
      )}
      {lastTried.current !== null && !connecting && (
        <Pressable onPress={() => { lastTried.current = null; setProblem(null); }} style={{ paddingVertical: 8 }}>
          <Text style={{ color: colors.accent }}>Scan again</Text>
        </Pressable>
      )}
      <TextInput
        value={text}
        onChangeText={setText}
        placeholder="Paste link"
        placeholderTextColor={colors.muted}
        autoCapitalize="none"
        autoCorrect={false}
        style={{ marginTop: 16, padding: 12, color: colors.text, backgroundColor: colors.panel, borderRadius: 8 }}
      />
      <Pressable
        onPress={() => void connect(text)}
        style={{ marginTop: 12, padding: 12, backgroundColor: colors.accent, borderRadius: 8, alignItems: 'center' }}
      >
        <Text style={{ color: colors.bg, fontWeight: '600' }}>Connect</Text>
      </Pressable>
      {problem && <Text style={{ color: colors.danger, marginTop: 12 }}>{problem}</Text>}
    </View>
  );
}
