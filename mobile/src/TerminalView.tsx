import { type Ref, useEffect, useImperativeHandle, useLayoutEffect, useRef, useState } from 'react';
import { StyleSheet } from 'react-native';
import { WebView, type WebViewMessageEvent } from 'react-native-webview';
import type { FromPage, ToPage } from '../terminal-web/terminal';
import { toBase64 } from './base64';
import { connect, type Feed } from './terminalFeed';
import { TERMINAL_HTML } from './terminalHtml';
import { colors } from './theme';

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
  /** The visible rows as text, when they change (at most 4 times a second). */
  onScreen?: (lines: string[]) => void;
  /** The server refused the socket for good (4403, 4404, 4409, 4423). */
  onClosed?: (code: number) => void;
  ref?: Ref<TerminalViewHandle>;
};

type Item = ToPage | Uint8Array;

/** Collects what goes to the page and delivers it as one injected script per animation frame;
 * output bytes queued in a row become one base64 chunk. */
function outbox(inject: (script: string) => void) {
  let items: Item[] = [];
  let frame: number | null = null;
  const flush = () => {
    frame = null;
    const msgs: ToPage[] = [];
    let run: Uint8Array[] = [];
    const endRun = () => {
      if (!run.length) return;
      const all = new Uint8Array(run.reduce((n, b) => n + b.length, 0));
      run.reduce((at, b) => (all.set(b, at), at + b.length), 0);
      msgs.push({ type: 'data', data: toBase64(all) });
      run = [];
    };
    for (const item of items) {
      if (item instanceof Uint8Array) run.push(item);
      else {
        endRun();
        msgs.push(item);
      }
    }
    endRun();
    items = [];
    if (msgs.length) inject(`${msgs.map((m) => `window.__teamaiTerminal(${JSON.stringify(m)})`).join(';')};true;`);
  };
  return {
    push(item: Item) {
      items.push(item);
      if (frame === null) frame = requestAnimationFrame(flush);
    },
    dispose() {
      if (frame !== null) cancelAnimationFrame(frame);
      frame = null;
      items = [];
    },
  };
}

/** A live terminal session drawn by xterm in a web view. The app owns the socket; the page only draws
 * and never sees the token, the device id or the unlock. Read-only unless `input` is set. */
export function TerminalView({ path, unlock = false, input = false, onScreen, onClosed, ref }: Props) {
  const web = useRef<WebView>(null);
  const feed = useRef<Feed | null>(null);
  // Bumped each time the page (re)loads and says it is ready; the socket follows the page.
  const [page, setPage] = useState(0);
  const latest = useRef({ onScreen, onClosed });
  useLayoutEffect(() => {
    latest.current = { onScreen, onClosed };
  });

  useEffect(() => {
    if (page === 0) return;
    const out = outbox((script) => web.current?.injectJavaScript(script));
    out.push({ type: 'reset' }); // the page may still show an earlier socket's output
    const f = connect(
      { path, unlock, input },
      {
        onSize: (cols, rows) => out.push({ type: 'size', cols, rows }),
        onData: (bytes) => out.push(bytes),
        onReset: () => out.push({ type: 'reset' }),
        onClosed: (code) => latest.current.onClosed?.(code),
      },
    );
    feed.current = f;
    return () => {
      f.close();
      out.dispose();
      if (feed.current === f) feed.current = null;
    };
  }, [path, unlock, input, page]);

  useImperativeHandle(ref, () => ({ send: (bytes: Uint8Array) => feed.current?.send(bytes) }), []);

  const onMessage = (e: WebViewMessageEvent) => {
    let msg: FromPage;
    try {
      msg = JSON.parse(e.nativeEvent.data) as FromPage;
    } catch {
      return;
    }
    if (msg.type === 'ready') setPage((p) => p + 1);
    else if (msg.type === 'screen' && Array.isArray(msg.lines)) latest.current.onScreen?.(msg.lines);
  };

  return (
    <WebView
      ref={web}
      style={styles.web}
      source={{ html: TERMINAL_HTML, baseUrl: 'about:blank' }}
      originWhitelist={['about:blank']}
      onShouldStartLoadWithRequest={(req) => req.url === 'about:blank'}
      onMessage={onMessage}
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
      dataDetectorTypes="none"
      textZoom={100}
      hideKeyboardAccessoryView
      bounces={false}
      overScrollMode="never"
    />
  );
}

const styles = StyleSheet.create({
  web: { flex: 1, backgroundColor: colors.bg },
});
