/** The terminal web view shows one inline page and goes nowhere else: only its own URL may load.
 * Used with `originWhitelist={['*']}` so every request reaches this check (a URL failing the
 * whitelist would be handed to the system browser instead). */
export function allowsNavigation(url: string): boolean {
  return url === 'about:blank';
}
