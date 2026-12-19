import { type Ref, useEffect, useImperativeHandle, useLayoutEffect, useRef, useState } from 'react';
import { StyleSheet } from 'react-native';
import { WebView, type WebViewMessageEvent } from 'react-native-webview';
import { createOutbox, parsePageMessage } from './terminalBridge';
import { connect, type Feed } from './terminalFeed';
import { TERMINAL_HTML } from './terminalHtml';
import { colors } from './theme';
import { allowsNavigation, mustReset, NO_DETECTORS } from './webNavigation';

export type TerminalViewHandle = {
  /** Writes bytes to the session; does nothing unless the view has `input`. */
  send(bytes: Uint8Array): void;
};

type Props = {
  /** The terminal socket, e.g. `/ws/operator/{slug}/terminal`. */
  path: string;
  /** Sends the held shell unlock with the socket. */
  unlock?: boolean;
  /** Lets `ref.send` write to the socket. Typing in the view itself stays off. */
  input?: boolean;
  /** The visible rows as text, when they change (at most 4 times a second) and after each `onUp(true)`. */
  onScreen?: (lines: string[], wrapped?: number[]) => void;
  /** The feed ended for good (4401 signed out, 4403, 4404, 4409, 4423). */
  onClosed?: (code: number) => void;
  /** The feed came up (true) or went down (false). */
  onUp?: (up: boolean) => void;
  ref?: Ref<TerminalViewHandle>;
};

const frames = { request: (cb: () => void) => requestAnimationFrame(cb), cancel: (id: number) => cancelAnimationFrame(id) };

/** A live terminal session drawn by xterm in a web view. The app owns the socket; the page only draws
 * and never sees the token, the device id or the unlock. Read-only unless `input` is set. */
export function TerminalView({ path, unlock = false, input = false, onScreen, onClosed, onUp, ref }: Props) {
  const web = useRef<WebView>(null);
  const feed = useRef<Feed | null>(null);
  // Bumped each time the page says it is ready; 0 while no page is loaded. The socket follows the page.
  const [page, setPage] = useState(0);
  // A new key mounts a fresh web view (after the OS killed the old one's content process).
  const [webKey, setWebKey] = useState(0);
  // The last reset's number: a screen of an earlier one shows what was there before the feed came up.
  const turn = useRef(0);
  const latest = useRef({ onScreen, onClosed, onUp, input });
  useLayoutEffect(() => {
    latest.current = { onScreen, onClosed, onUp, input };
  });

  useEffect(() => {
    if (page === 0) return;
    const out = createOutbox((script) => web.current?.injectJavaScript(script), frames);
    const reset = () => out.push({ type: 'reset', turn: ++turn.current });
    reset(); // the page may still show an earlier socket's output
    const f = connect(
      { path, unlock, input: () => latest.current.input },
      {
        onSize: (cols, rows) => out.push({ type: 'size', cols, rows }),
        onData: (bytes) => out.push(bytes),
        onReset: reset,
        onClosed: (code) => latest.current.onClosed?.(code),
        onUp: (up) => latest.current.onUp?.(up),
      },
    );
    feed.current = f;
    return () => {
      f.close();
      out.dispose();
      if (feed.current === f) feed.current = null;
    };
  }, [path, unlock, page]);

  useImperativeHandle(ref, () => ({ send: (bytes: Uint8Array) => feed.current?.send(bytes) }), []);

  const onMessage = (e: WebViewMessageEvent) => {
    const msg = parsePageMessage(e.nativeEvent.data);
    if (msg?.type === 'ready') setPage((p) => p + 1);
    else if (msg?.type === 'screen' && msg.turn === turn.current) latest.current.onScreen?.(msg.lines, msg.wrapped);
  };

  // The page is gone: stop the feed and mount a new web view; its `ready` starts the feed again.
  const restart = () => {
    setPage(0);
    setWebKey((k) => k + 1);
  };

  return (
    <WebView
      key={webKey}
      ref={web}
      style={styles.web}
      source={{ html: TERMINAL_HTML, baseUrl: 'about:blank' }}
      // '*' so that every navigation reaches our check: a URL failing the whitelist would be handed
      // to the system browser by react-native-webview instead of being refused.
      originWhitelist={['*']}
      onShouldStartLoadWithRequest={(req) => allowsNavigation(req.url)}
      // A navigation that got through anyway (Android, a late answer above): stop it and start over.
      onNavigationStateChange={(nav) => {
        if (!mustReset(nav.url)) return;
        web.current?.stopLoading();
        restart();
      }}
      onMessage={onMessage}
      onContentProcessDidTerminate={restart}
      onRenderProcessGone={restart}
      // No files, no cookies, no storage, no windows: the page needs none of them.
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
      // A read-only screen: no link previews, no detected phone numbers, no system text zoom.
      allowsLinkPreview={false}
      dataDetectorTypes={NO_DETECTORS}
      textZoom={100}
      // Android draws text at 8px or more unless told otherwise, while xterm sizes its cells for the
      // font asked for: a wide terminal (a smaller font) came out with letters squeezed and cut off.
      minimumFontSize={1}
      hideKeyboardAccessoryView
      bounces={false}
      overScrollMode="never"
    />
  );
}

const styles = StyleSheet.create({
  web: { flex: 1, backgroundColor: colors.bg },
});
