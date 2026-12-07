/** What the app does with a link from outside (the `teamai` scheme, or the app id expo-linking falls back
 * to): nothing it names is opened. A link that launched the app opens the home screen; one that arrives
 * while the app runs is dropped (expo-router's `redirectSystemPath` contract: a falsy answer is ignored and
 * the app stays where it is). So no web page can pop the password sheet, keep the unlock alive, clear the
 * Files dot, discard a recording or open a handed file or the sitemap. */
export function systemPath(event: { path: string; initial: boolean }): string | null {
  return event.initial ? '/' : null;
}
