import DOMPurify from 'dompurify'
import { Marked } from 'marked'

// Ticket and Display text can carry prompt-injected content, so this module is
// the security boundary: no raw HTML, no images, only http/https/mailto links.
const SAFE_URI = /^(?:https?:|mailto:)/i

const escapeAttr = (s: string) =>
  s.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;')

const md = new Marked({
  gfm: true,
  renderer: {
    html: () => '',
    image: ({ href, text }) =>
      SAFE_URI.test(href) ? `<a href="${escapeAttr(href)}">${escapeAttr(text || href)}</a>` : escapeAttr(text),
    link(token) {
      const inner = this.parser.parseInline(token.tokens)
      return SAFE_URI.test(token.href) ? `<a href="${escapeAttr(token.href)}">${inner}</a>` : inner
    },
  },
})

// A dedicated instance, so the hook below never reaches other DOMPurify users.
const purify = DOMPurify()
purify.addHook('afterSanitizeAttributes', (node) => {
  if (node.tagName === 'A') {
    node.setAttribute('target', '_blank')
    node.setAttribute('rel', 'noopener noreferrer')
  }
})

// Only what marked (GFM) emits; anything else is dropped even if it reaches the sanitizer.
const ALLOWED_TAGS = [
  'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'p', 'br', 'hr', 'blockquote', 'ul', 'ol', 'li',
  'pre', 'code', 'em', 'strong', 'del', 'a',
  'table', 'thead', 'tbody', 'tr', 'th', 'td', 'input',
]
const ALLOWED_ATTR = ['href', 'target', 'rel', 'align', 'start', 'type', 'checked', 'disabled']

export function sanitizeHtml(html: string): string {
  return purify.sanitize(html, { ALLOWED_TAGS, ALLOWED_ATTR, ALLOWED_URI_REGEXP: SAFE_URI })
}

export function renderMarkdown(text: string): string {
  return sanitizeHtml(md.parse(text, { async: false }))
}
