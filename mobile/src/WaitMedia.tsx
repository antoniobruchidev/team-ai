import { useAudioPlayer } from 'expo-audio';
import { VideoView, useVideoPlayer } from 'expo-video';
import { useEffect, useMemo, useRef, useState } from 'react';
import { Image, Pressable, StyleSheet, Text, View } from 'react-native';
import { WebView } from 'react-native-webview';
import { api, authHeaders } from '@/api';
import { cachedSession } from '@/session';
import { colors } from '@/theme';
import { isBlobRef, mediaList, type Media } from '@/waitMedia';
import type { Wait } from '@/waits';

export const PAGE_CSP = "default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; media-src data:";

/** The page's document with the policy first: the page cannot load or send anything outside itself. */
export const pageDocument = (html: string): string =>
  `<meta http-equiv="Content-Security-Policy" content="${PAGE_CSP}">${html}`;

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

/** The node's page, alone: no headers, no cookies, no storage, and no navigation after the first load. */
function HtmlPage({ html }: { html: string }) {
  const loaded = useRef(false);
  return (
    <View style={styles.page}>
      <WebView
        originWhitelist={['about:blank']}
        source={{ html: pageDocument(html) }}
        javaScriptEnabled
        incognito
        setSupportMultipleWindows={false}
        nestedScrollEnabled
        onShouldStartLoadWithRequest={() => {
          if (loaded.current) return false;
          loaded.current = true;
          return true;
        }}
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
