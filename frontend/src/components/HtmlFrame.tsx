const CSP =
  `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; ` +
  `script-src 'unsafe-inline'; img-src data: blob:; font-src data:">`

/** The page with a CSP meta first in its head: no network, only what it carries inline. */
export function withCsp(html: string): string {
  const head = /<head(\s[^>]*)?>/i.exec(html)
  if (head) {
    const at = head.index + head[0].length
    return html.slice(0, at) + CSP + html.slice(at)
  }
  return `<head>${CSP}</head>${html}`
}

/** An HTML page rendered in a sandboxed frame: scripts may run, but with an opaque origin (no access to TeamAI) and no network. */
export default function HtmlFrame({ html, title }: { html: string; title: string }) {
  return <iframe className="html-frame" title={title} sandbox="allow-scripts" srcDoc={withCsp(html)} />
}
