import MarkdownIt, { type Token } from 'markdown-it';

/** A run of text with its look. Nothing here can be tapped or fetched: a link is its text followed by
 * its address as plain text, an image is its alt text, raw HTML is literal text. */
export interface Span {
  text: string;
  bold?: true;
  italic?: true;
  code?: true;
}

export type Block =
  | { type: 'paragraph'; spans: Span[] }
  | { type: 'heading'; level: number; spans: Span[] }
  | { type: 'code'; text: string }
  | { type: 'quote'; blocks: Block[] }
  | { type: 'list'; ordered: boolean; start: number; items: Block[][] }
  | { type: 'rule' }
  | { type: 'table'; rows: Span[][][] };


// `html: false` makes markdown-it escape raw HTML into text; `linkify: false` leaves bare addresses alone.
const md = new MarkdownIt({ html: false, linkify: false, typographer: false });

const plain = (text: string, bold: boolean, italic: boolean, code = false): Span => ({
  text,
  ...(bold ? { bold: true as const } : {}),
  ...(italic ? { italic: true as const } : {}),
  ...(code ? { code: true as const } : {}),
});

function push(out: Span[], span: Span): void {
  if (!span.text) return;
  const last = out[out.length - 1];
  if (last && !last.code && !span.code && last.bold === span.bold && last.italic === span.italic) {
    last.text += span.text;
  } else {
    out.push(span);
  }
}

function inlineSpans(token: Token | undefined): Span[] {
  const out: Span[] = [];
  let bold = false;
  let italic = false;
  const hrefs: string[] = [];
  for (const t of token?.children ?? []) {
    switch (t.type) {
      case 'strong_open':
        bold = true;
        break;
      case 'strong_close':
        bold = false;
        break;
      case 'em_open':
        italic = true;
        break;
      case 'em_close':
        italic = false;
        break;
      case 'link_open':
        hrefs.push(String(t.attrGet('href') ?? ''));
        break;
      case 'link_close': {
        const href = hrefs.pop();
        if (href) push(out, plain(` (${href})`, false, false));
        break;
      }
      case 'code_inline':
        push(out, plain(t.content, bold, italic, true));
        break;
      case 'softbreak':
      case 'hardbreak':
        push(out, plain('\n', bold, italic));
        break;
      case 'image':
        push(out, plain(t.content, bold, italic));
        break;
      default:
        // text, html_inline (literal), and anything else that carries text
        push(out, plain(t.content, bold, italic));
    }
  }
  return out;
}

/** Blocks from `i` up to the token that closes the current container; returns the next index. */
function walk(tokens: Token[], i: number): [Block[], number] {
  const out: Block[] = [];
  while (i < tokens.length) {
    const t = tokens[i];
    switch (t.type) {
      case 'paragraph_open':
        out.push({ type: 'paragraph', spans: inlineSpans(tokens[i + 1]) });
        i += 3;
        break;
      case 'heading_open':
        out.push({ type: 'heading', level: Number(t.tag.slice(1)) || 1, spans: inlineSpans(tokens[i + 1]) });
        i += 3;
        break;
      case 'fence':
      case 'code_block':
        out.push({ type: 'code', text: t.content });
        i += 1;
        break;
      case 'html_block':
        out.push({ type: 'paragraph', spans: [{ text: t.content.replace(/\s+$/, '') }] });
        i += 1;
        break;
      case 'hr':
        out.push({ type: 'rule' });
        i += 1;
        break;
      case 'blockquote_open': {
        const [inner, next] = walk(tokens, i + 1);
        out.push({ type: 'quote', blocks: inner });
        i = next + 1;
        break;
      }
      case 'bullet_list_open':
      case 'ordered_list_open': {
        const ordered = t.type === 'ordered_list_open';
        const start = Number(t.attrGet('start')) || 1;
        const items: Block[][] = [];
        i += 1;
        while (i < tokens.length && tokens[i].type === 'list_item_open') {
          const [inner, next] = walk(tokens, i + 1);
          items.push(inner);
          i = next + 1;
        }
        out.push({ type: 'list', ordered, start, items });
        i += 1; // the list's close
        break;
      }
      case 'table_open': {
        const rows: Span[][][] = [];
        i += 1;
        while (i < tokens.length && tokens[i].type !== 'table_close') {
          if (tokens[i].type === 'tr_open') rows.push([]);
          else if (tokens[i].type === 'th_open' || tokens[i].type === 'td_open') {
            rows[rows.length - 1]?.push(inlineSpans(tokens[i + 1]));
          }
          i += 1;
        }
        out.push({ type: 'table', rows });
        i += 1;
        break;
      }
      default:
        if (t.type.endsWith('_close')) return [out, i];
        i += 1;
    }
  }
  return [out, i];
}

/** Agent text is shown up to this many characters; the rest stays on the desktop. */
export const MAX_TEXT = 20_000;
export const CUT_LINE = '… cut here; the rest is on the desktop';

/** True when `blocks` would cut `text`. */
export const isCut = (text: string): boolean => text.length > MAX_TEXT;

/** The tokens of `text` as native-friendly blocks. Untrusted text: pure, and it never produces an
 * address to load or a handler to run. Text past `max` is cut and a last line says so. */
export function blocks(text: string, max = MAX_TEXT): Block[] {
  const cut = text.length > max;
  const out = walk(md.parse(cut ? text.slice(0, max) : text, {}), 0)[0];
  if (cut) out.push({ type: 'paragraph', spans: [{ text: CUT_LINE, italic: true }] });
  return out;
}

/** A value as it is drawn: its first `MAX_TEXT` characters, then the cut line. */
export const clip = (text: string): string => (isCut(text) ? `${text.slice(0, MAX_TEXT)}\n${CUT_LINE}` : text);

const memo = new Map<string, Block[]>();
const MEMO_MAX = 50;

/** `blocks`, remembered for the same text so a re-render does not parse it again. */
export function blocksOf(text: string): Block[] {
  // Keyed on what is parsed, so a huge text is not held in memory.
  const key = isCut(text) ? text.slice(0, MAX_TEXT) : text;
  const hit = memo.get(key);
  if (hit) return hit;
  const out = blocks(text);
  if (memo.size >= MEMO_MAX) memo.delete(memo.keys().next().value as string);
  memo.set(key, out);
  return out;
}
