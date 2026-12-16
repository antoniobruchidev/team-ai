import { useAudioPlayer } from 'expo-audio';
import { VideoView, useVideoPlayer } from 'expo-video';
import { useEffect, useMemo, useRef, useState } from 'react';
import { Image, Pressable, StyleSheet, Text, View } from 'react-native';
import { WebView } from 'react-native-webview';
import { api, authHeaders } from '@/api';
import { withPolicy } from '@/handed';
import { cachedSession } from '@/session';
import { colors } from '@/theme';
import { allowsNavigation, mustReset, NO_DETECTORS } from '@/webNavigation';
import { isBlobRef, mediaList, PAGE_CSP, type Media } from '@/waitMedia';
import type { Wait } from '@/waits';

/** A raw node input, or what its blob reference holds; undefined when it cannot be fetched. */
async function resolve(runId: string, v: unknown): Promise<unknown> {
  if (!isBlobRef(v)) return v;
  try {
    const res = await api<{ value: unknown }>(`/api/runs/${encodeURIComponent(runId)}/blobs/${encodeURIComponent(v.$blob)}`);
    return res.value;
  } catch {
    return undefined;
  }
}

/** A waiting Display's clip, then `children` (its text), then its page. The card is keyed by the wait, so each reference is resolved once per wait. */
export function WaitDisplay({ wait, slug, children }: { wait: Wait; slug: string | null; children?: React.ReactNode }) {
  const [shown, setShown] = useState<{ media: Media[]; html: string | null }>({ media: [], html: null });
  useEffect(() => {
    let live = true;
    const d = wait.display;
    if (!d || !slug) return;
    void (async () => {
      const [clip, html] = await Promise.all([resolve(wait.run_id, d.clip), resolve(wait.run_id, d.html)]);
      const session = cachedSession();
      if (!live) return;
      setShown({
        media: session && clip !== undefined && clip !== null ? mediaList(session.base, slug, clip) : [],
        html: typeof html === 'string' && html ? html : null,
      });
    })();
    return () => {
      live = false;
    };
    // The card is remounted for another wait: these are fixed for its life.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return (
    <>
      {shown.media.map((m, i) => (
        <MediaItem key={`${i}:${m.url}`} media={m} />
      ))}
      {children}
      {shown.html !== null && <HtmlPage html={shown.html} />}
    </>
  );
}

function MediaItem({ media }: { media: Media }) {
  if (media.kind === 'image') return <Photo url={media.url} />;
  if (media.kind === 'video') return <Clip url={media.url} />;
  return <Sound url={media.url} />;
}

function Photo({ url }: { url: string }) {
  const [failed, setFailed] = useState(false);
  if (failed) return null;
  return (
    <Image
      source={{ uri: url, headers: authHeaders() }}
      style={styles.image}
      resizeMode="contain"
      onError={() => setFailed(true)}
      accessibilityIgnoresInvertColors
    />
  );
}

function Clip({ url }: { url: string }) {
  const source = useMemo(() => ({ uri: url, headers: authHeaders() }), [url]);
  const player = useVideoPlayer(source);
  return <VideoView player={player} style={styles.video} nativeControls contentFit="contain" />;
}

function Sound({ url }: { url: string }) {
  const source = useMemo(() => ({ uri: url, headers: authHeaders() }), [url]);
  const player = useAudioPlayer(source);
  const [playing, setPlaying] = useState(false);
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={playing ? 'Pause audio' : 'Play audio'}
      onPress={() => {
        if (playing) player.pause();
        else player.play();
        setPlaying(!playing);
      }}
      style={styles.audio}
    >
      <Text style={styles.audioText}>{playing ? 'Pause' : 'Play audio'}</Text>
    </Pressable>
  );
}

/** The node's page, alone: no headers, no cookies, no storage, no navigation, no network. Its own script runs. */
function HtmlPage({ html }: { html: string }) {
  const web = useRef<WebView>(null);
  // A new key mounts a fresh web view showing the page again.
  const [key, setKey] = useState(0);
  const source = useMemo(() => ({ html: withPolicy(html, PAGE_CSP), baseUrl: 'about:blank' }), [html]);
  return (
    <View style={styles.page}>
      <WebView
        key={key}
        ref={web}
        source={source}
        javaScriptEnabled
        // '*' so every navigation reaches our check: a URL failing the whitelist would be handed to the system.
        originWhitelist={['*']}
        onShouldStartLoadWithRequest={(req) => allowsNavigation(req.url)}
        // A navigation that got through anyway (Android, a late answer above): stop it and show the page again.
        onNavigationStateChange={(nav) => {
          if (!mustReset(nav.url)) return;
          web.current?.stopLoading();
          setKey((k) => k + 1);
        }}
        allowFileAccess={false}
        allowFileAccessFromFileURLs={false}
        allowUniversalAccessFromFileURLs={false}
        thirdPartyCookiesEnabled={false}
        sharedCookiesEnabled={false}
        domStorageEnabled={false}
        cacheEnabled={false}
        incognito
        setSupportMultipleWindows={false}
        javaScriptCanOpenWindowsAutomatically={false}
        mixedContentMode="never"
        allowsLinkPreview={false}
        dataDetectorTypes={NO_DETECTORS}
        nestedScrollEnabled
        style={styles.web}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  image: { width: '100%', height: 240, backgroundColor: colors.panel2, borderRadius: 8 },
  video: { width: '100%', height: 220, backgroundColor: '#000', borderRadius: 8 },
  audio: {
    minHeight: 44,
    justifyContent: 'center',
    alignItems: 'center',
    borderRadius: 10,
    backgroundColor: colors.panel2,
    borderWidth: 1,
    borderColor: colors.border,
  },
  audioText: { color: colors.text, fontSize: 15 },
  page: { height: 360, borderRadius: 8, overflow: 'hidden', borderWidth: 1, borderColor: colors.border },
  web: { flex: 1, backgroundColor: '#fff' },
});
