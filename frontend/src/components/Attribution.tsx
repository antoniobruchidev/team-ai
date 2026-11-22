/** The author attribution that LICENSE-ADDITIONAL-TERMS.md (AGPL-3.0 section 7(b)) requires:
 *  a working link, legible and reachable from the main view. Do not remove or hide it. */
export const ATTRIBUTION_TEXT = 'Built on TeamAI by Antonio Bruchi'
export const ATTRIBUTION_URL = 'https://antoniobruchi.dev'

export default function Attribution() {
  return (
    <footer className="attribution">
      <a href={ATTRIBUTION_URL} target="_blank" rel="noopener">
        {ATTRIBUTION_TEXT}
      </a>
    </footer>
  )
}
