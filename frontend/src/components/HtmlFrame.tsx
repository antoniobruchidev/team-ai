const CSP =
  `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; ` +
  `script-src 'unsafe-inline'; img-src data: blob:; font-src data:">`

/** The page with a CSP meta as the first thing the parser sees: it loads nothing but what it carries inline.
 * Never parsed for a head, so comments, scripts or titles cannot hide it; only a leading doctype stays first,
 * so the page is not pushed into quirks mode. */
export function withCsp(html: string): string {
  const doctype = /^\s*<!doctype[^>]*>/i.exec(html)
  const at = doctype ? doctype[0].length : 0
  return html.slice(0, at) + CSP + html.slice(at)
}

/** An HTML page rendered in a sandboxed frame: scripts may run, but with an opaque origin (no access to TeamAI),
 * and nothing loads from the network. That does not keep what the page shows in it: no CSP stops a script's WebRTC
 * connection, nor `<link rel=preconnect>`, and both can tell another computer something. */
export default function HtmlFrame({ html, title }: { html: string; title: string }) {
  return <iframe className="html-frame" title={title} sandbox="allow-scripts" srcDoc={withCsp(html)} />
}
