/** The terminal web view shows one inline page and goes nowhere else: only its own URL may load.
 * Used with `originWhitelist={['*']}` so every request reaches this check (a URL failing the
 * whitelist would be handed to the system browser instead). */
export function allowsNavigation(url: string): boolean {
  return url === 'about:blank';
}

/** A web view whose page is somewhere other than the inline page must be stopped and mounted afresh.
 * Android lets a navigation through when the app has not answered `onShouldStartLoadWithRequest` within
 * 250 ms (SHOULD_OVERRIDE_URL_LOADING_TIMEOUT in react-native-webview's RNCWebViewClient.java), so the
 * check above is not enough there. An empty URL is not a navigation: nothing has loaded yet. */
export function mustReset(url: string): boolean {
  return url !== '' && url !== 'about:blank';
}

/** No phone numbers or addresses turned into links (an iPhone setting). Always a list: on Android the
 * library hands the value to native code as it is, and a bare string aborts the app there. */
export const NO_DETECTORS: ['none'] = ['none'];
