import { useLocalSearchParams, useRouter } from 'expo-router';
import { useEffect, useRef, useState } from 'react';
import { Image, Platform, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { WebView } from 'react-native-webview';
import { api, ApiError, apiRaw } from '@/api';
import { reportFailure } from '@/authSignal';
import { toBase64 } from '@/base64';
import { SAFE_HTML_LINE, byteLimit, safeParam, sizeText, tooLarge, viewerFor, withCsp, type HandedFile, type Viewer } from '@/handed';
import { Markdown } from '@/Markdown';
import { clip } from '@/markdown';
import { colors } from '@/theme';
import { allowsNavigation, mustReset } from '@/webNavigation';

const MONO = Platform.select({ ios: 'Menlo', default: 'monospace' });

type Shown =
  | { status: 'loading' }
  | { status: 'error'; text: string }
  | { status: 'large'; size: number }
  | { status: 'ready'; viewer: Viewer; body: string };

/** One handed file. Its text is untrusted: markdown and text are native text, HTML is drawn with
 * JavaScript off and nothing loaded from anywhere, an image is shown from memory. */
export default function FileScreen() {
  const params = useLocalSearchParams<{ slug: string; id: string }>();
  // Only what the backend issues: anything else (`..`, `/`, ...) could change the path asked for.
  const slug = safeParam(params.slug);
  const id = safeParam(params.id);
  // One body per file: nothing shown for one file survives a change of parameters.
  return <FileBody key={`${slug}/${id}`} slug={slug} id={id} />;
}

function FileBody({ slug, id }: { slug: string | null; id: string | null }) {
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const [file, setFile] = useState<HandedFile | null>(null);
  const [shown, setShown] = useState<Shown>({ status: 'loading' });

  useEffect(() => {
    let live = true;
    if (!slug || !id) {
      setShown({ status: 'error', text: 'This file is gone.' });
      return;
    }
    const base = `/api/workflows/${slug}/files`;
    (async () => {
      try {
        const all = await api<HandedFile[]>(base);
        const entry = Array.isArray(all) ? all.find((f) => f?.id === id) : undefined;
        if (!live) return;
        if (!entry) return setShown({ status: 'error', text: 'This file is gone.' });
        setFile(entry);
        if (tooLarge(entry.kind, entry.size)) return setShown({ status: 'large', size: entry.size });
        let res: Response;
        try {
          res = await apiRaw(`${base}/${id}`, { maxBytes: byteLimit(entry.kind) });
        } catch (e) {
          if (e instanceof ApiError && e.code === 'too_large') {
            if (live) setShown({ status: 'large', size: entry.size });
            return;
          }
          throw e;
        }
        const viewer = viewerFor(entry.kind, res.headers.get('Content-Type'));
        if (viewer === 'none') {
          if (live) setShown({ status: 'error', text: 'This file cannot be shown on the phone.' });
          return;
        }
        let body: string;
        if (viewer === 'image') {
          const bytes = new Uint8Array(await res.arrayBuffer());
          const mime = (res.headers.get('Content-Type') ?? '').split(';')[0].trim().toLowerCase();
          body = `data:${mime};base64,${toBase64(bytes)}`;
        } else {
          body = await res.text();
          if (tooLarge(entry.kind, body.length)) {
            if (live) setShown({ status: 'large', size: body.length });
            return;
          }
        }
        if (live) setShown({ status: 'ready', viewer, body });
      } catch (e) {
        reportFailure(e);
        if (live) setShown({ status: 'error', text: 'Could not load this file.' });
      }
    })();
    return () => {
      live = false;
    };
  }, [slug, id]);

  return (
    <View style={[styles.screen, { paddingTop: insets.top + 6 }]}>
      <View style={styles.head}>
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Back"
          onPress={() => (router.canGoBack() ? router.back() : router.replace('/files'))}
          style={styles.back}
        >
          <Text style={styles.backText}>Back</Text>
        </Pressable>
        <View style={styles.headText}>
          <Text numberOfLines={1} style={styles.title}>
            {file?.title ?? 'File'}
          </Text>
          <Text numberOfLines={1} style={styles.muted}>
            {slug === 'super' ? 'From Super' : 'From the Operator'}
            {file ? ` · ${file.path}` : ''}
          </Text>
        </View>
      </View>
      <Body shown={shown} title={file?.title ?? ''} />
    </View>
  );
}

function Body({ shown, title }: { shown: Shown; title: string }) {
  if (shown.status === 'loading') return <Text style={[styles.muted, styles.pad]}>Loading…</Text>;
  if (shown.status === 'error') return <Text style={[styles.error, styles.pad]}>{shown.text}</Text>;
  if (shown.status === 'large') {
    return <Text style={[styles.muted, styles.pad]}>{`Too large to show on the phone (${sizeText(shown.size)})`}</Text>;
  }
  switch (shown.viewer) {
    case 'markdown':
      return (
        <ScrollView contentContainerStyle={styles.pad}>
          <Markdown text={shown.body} />
        </ScrollView>
      );
    case 'text':
      return (
        <ScrollView contentContainerStyle={styles.pad}>
          <ScrollView horizontal>
            <Text selectable style={styles.mono}>
              {clip(shown.body)}
            </Text>
          </ScrollView>
        </ScrollView>
      );
    case 'image':
      return (
        <View style={styles.imageBox}>
          <Image accessibilityLabel={title} source={{ uri: shown.body }} style={styles.image} resizeMode="contain" />
        </View>
      );
    case 'html':
      return (
        <>
          <Text style={[styles.muted, styles.line]}>{SAFE_HTML_LINE}</Text>
          <HtmlView html={shown.body} />
        </>
      );
    default:
      return null;
  }
}

/** A handed HTML page: no script, no network (the policy meta), no navigation, no files, no storage. */
function HtmlView({ html }: { html: string }) {
  const web = useRef<WebView>(null);
  // A new key mounts a fresh web view showing the page again.
  const [key, setKey] = useState(0);
  return (
    <WebView
      key={key}
      ref={web}
      style={styles.web}
      source={{ html: withCsp(html), baseUrl: 'about:blank' }}
      // The control: nothing in the page runs.
      javaScriptEnabled={false}
      // '*' so that every navigation reaches our check, which refuses all but the page itself: a URL
      // failing the whitelist would be handed to the system by react-native-webview instead.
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
      dataDetectorTypes="none"
      mediaPlaybackRequiresUserAction
      allowsInlineMediaPlayback={false}
    />
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  head: { flexDirection: 'row', alignItems: 'center', gap: 12, paddingHorizontal: 10, paddingBottom: 6 },
  headText: { flex: 1 },
  back: { minWidth: 40, height: 40, alignItems: 'center', justifyContent: 'center' },
  backText: { color: colors.accent, fontSize: 16 },
  title: { color: colors.text, fontSize: 18, fontWeight: '600' },
  muted: { color: colors.muted, fontSize: 13 },
  error: { color: colors.danger, fontSize: 14 },
  pad: { padding: 12 },
  line: { paddingHorizontal: 12, paddingBottom: 6 },
  mono: { color: colors.text, fontFamily: MONO, fontSize: 13 },
  imageBox: { flex: 1, padding: 8 },
  image: { flex: 1, width: '100%' },
  web: { flex: 1, backgroundColor: '#ffffff' },
});
