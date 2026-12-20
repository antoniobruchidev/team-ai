import { blocks, blocksOf, clip, isCut, type Block, type Span } from './markdown';

const spansText = (s: Span[]) => s.map((x) => x.text).join('');

/** Every string anywhere in the tree, to look for something that must not be there. */
const everything = (b: unknown): string => JSON.stringify(b);

describe('blocks', () => {
  it('reads paragraphs and headings', () => {
    const out = blocks('# Title\n\nHello world\n\nSecond');
    expect(out).toHaveLength(3);
    expect(out[0]).toMatchObject({ type: 'heading', level: 1 });
    expect(spansText((out[0] as Extract<Block, { type: 'heading' }>).spans)).toBe('Title');
    expect(out[1].type).toBe('paragraph');
  });

  it('marks bold, italic and inline code', () => {
    const [p] = blocks('a **b** *c* `d`') as Extract<Block, { type: 'paragraph' }>[];
    expect(p.spans).toEqual([
      { text: 'a ' },
      { text: 'b', bold: true },
      { text: ' ' },
      { text: 'c', italic: true },
      { text: ' ' },
      { text: 'd', code: true },
    ]);
  });

  it('nests bold inside italic', () => {
    const [p] = blocks('*a **b***') as Extract<Block, { type: 'paragraph' }>[];
    expect(p.spans).toEqual([
      { text: 'a ', italic: true },
      { text: 'b', italic: true, bold: true },
    ]);
  });

  it('keeps a fenced block whole', () => {
    const out = blocks('```py\nx = 1\n  y = 2\n```');
    expect(out).toEqual([{ type: 'code', text: 'x = 1\n  y = 2\n' }]);
  });

  it('reads ordered and unordered lists, nested', () => {
    const out = blocks('- one\n  - inner\n- two\n\n3. x\n4. y');
    const list = out[0] as Extract<Block, { type: 'list' }>;
    expect(list).toMatchObject({ type: 'list', ordered: false });
    expect(list.items).toHaveLength(2);
    const nested = list.items[0].find((b) => b.type === 'list') as Extract<Block, { type: 'list' }>;
    expect(nested.items).toHaveLength(1);
    expect(spansText((nested.items[0][0] as Extract<Block, { type: 'paragraph' }>).spans)).toBe('inner');
    expect(out[1]).toMatchObject({ type: 'list', ordered: true, start: 3 });
  });

  it('reads blockquotes and rules', () => {
    const out = blocks('> quoted\n\n---');
    expect(out[0]).toMatchObject({ type: 'quote' });
    expect((out[0] as Extract<Block, { type: 'quote' }>).blocks[0].type).toBe('paragraph');
    expect(out[1]).toEqual({ type: 'rule' });
  });

  it('reads a table as plain rows of cells', () => {
    const out = blocks('| a | b |\n|---|---|\n| 1 | **2** |');
    const t = out[0] as Extract<Block, { type: 'table' }>;
    expect(t.type).toBe('table');
    expect(t.rows.map((r) => r.map(spansText))).toEqual([
      ['a', 'b'],
      ['1', '2'],
    ]);
  });

  it('shows a link as its text and its address, never as something to tap', () => {
    const out = blocks('see [the docs](https://203.0.113.5/x) now');
    const [p] = out as Extract<Block, { type: 'paragraph' }>[];
    expect(spansText(p.spans)).toBe('see the docs (https://203.0.113.5/x) now');
    expect(everything(out)).not.toMatch(/href|onPress|url/i);
  });

  it('shows an image as its alt text and produces nothing to load', () => {
    const out = blocks('before ![a cat](https://203.0.113.5/cat.png) after');
    const [p] = out as Extract<Block, { type: 'paragraph' }>[];
    expect(spansText(p.spans)).toBe('before a cat after');
    expect(everything(out)).not.toContain('203.0.113.5');
    expect(everything(out)).not.toMatch(/src|uri|http/i);
  });

  it('keeps a script tag as literal text', () => {
    const out = blocks('<script>alert(1)</script>\n\nhi <b>there</b> <img src="http://127.0.0.1/x">');
    expect(out[0].type).toBe('paragraph');
    expect(spansText((out[0] as Extract<Block, { type: 'paragraph' }>).spans)).toBe('<script>alert(1)</script>');
    expect(spansText((out[1] as Extract<Block, { type: 'paragraph' }>).spans)).toBe(
      'hi <b>there</b> <img src="http://127.0.0.1/x">',
    );
  });

  it('keeps a javascript link as plain text', () => {
    const [p] = blocks('[x](javascript:alert(1))') as Extract<Block, { type: 'paragraph' }>[];
    expect(spansText(p.spans)).toBe('[x](javascript:alert(1))');
  });

  it('does not link a bare address', () => {
    const [p] = blocks('go to https://203.0.113.5 now') as Extract<Block, { type: 'paragraph' }>[];
    expect(p.spans).toEqual([{ text: 'go to https://203.0.113.5 now' }]);
  });

  it('does not throw on 200 kB, on deep nesting or on nonsense', () => {
    expect(() => blocks('word '.repeat(40_000))).not.toThrow();
    expect(() => blocks('- a\n'.repeat(50_000))).not.toThrow();
    expect(() => blocks('> '.repeat(5000) + 'x')).not.toThrow();
    expect(() => blocks('*'.repeat(100_000))).not.toThrow();
    expect(() => blocks('\u0000[](<>)![]()`')).not.toThrow();
    expect(blocks('')).toEqual([]);
  });
});

describe('the input cap', () => {
  it('cuts text past 20 000 characters and says where the rest is', () => {
    const out = blocks('a'.repeat(30_000));
    const text = out.map((b) => (b.type === 'paragraph' ? spansText(b.spans) : '')).join('\n');
    expect(text.length).toBeLessThan(20_100);
    expect(text).toContain('… cut here; the rest is on the desktop');
    expect(text).not.toContain('a'.repeat(20_001));
  });

  it('leaves text of exactly 20 000 characters whole', () => {
    const out = blocks('b'.repeat(20_000));
    expect(out).toHaveLength(1);
    expect(JSON.stringify(out)).not.toContain('cut here');
  });

  it('reports whether text would be cut', () => {
    expect(isCut('x'.repeat(20_000))).toBe(false);
    expect(isCut('x'.repeat(20_001))).toBe(true);
  });

  it('clips a value to what is drawn, with the cut line', () => {
    expect(clip('short')).toBe('short');
    const out = clip('y'.repeat(30_000));
    expect(out.startsWith('y'.repeat(20_000))).toBe(true);
    expect(out.endsWith('… cut here; the rest is on the desktop')).toBe(true);
    expect(out.length).toBeLessThan(20_100);
  });

  it('leaves a longer text whole when asked to', () => {
    const text = 'a'.repeat(50_000);
    expect(blocks(text, Infinity)).toEqual([{ type: 'paragraph', spans: [{ text }] }]);
  });

  it('does not keep a huge text in the memo', () => {
    const big = 'z'.repeat(1_000_000) + 'q';
    expect(blocksOf(big)).toBe(blocksOf('z'.repeat(1_000_000) + 'r'));
  });

  it('keeps the same blocks for the same text', () => {
    expect(blocksOf('same *text*')).toBe(blocksOf('same *text*'));
  });
});
