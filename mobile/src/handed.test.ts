import {
  LOCKED_TITLE,
  TEXT_MAX,
  keepFailed,
  keepKnown,
  safeParam,
  SAFE_HTML_LINE,
  HANDED_FILE_MAX,
  byteLimit,
  newestRead,
  type HandoffState,
  keyBytes,
  merged,
  shellView,
  keyRowShown,
  sizeText,
  tooLarge,
  utf8,
  viewerFor,
  visible,
  withCsp,
  type HandedFile,
  type Handoff,
} from './handed';

const file = (id: string, at: number, extra: Partial<HandedFile> = {}): HandedFile => ({
  id,
  title: `file ${id}`,
  path: `/w/${id}.md`,
  kind: 'md',
  size: 10,
  handed_at: at,
  ...extra,
});

const cmd = (id: string, at: number, extra: Partial<Handoff> = {}): Handoff => ({
  id,
  slug: 'wf',
  command: `echo ${id}`,
  reason: 'why',
  cwd: '/home/o',
  state: 'waiting',
  exit: null,
  created_at: at,
  ...extra,
});

describe('merged', () => {
  it('lists the four lists newest first', () => {
    const items = merged([file('f1', 10), file('f2', 40)], [cmd('c1', 30)], [file('s1', 20)], [cmd('s2', 50, { slug: 'super' })]);
    expect(items.map((i) => i.id)).toEqual(['s2', 'f2', 'c1', 's1', 'f1']);
  });

  it('sets kind and from on each item', () => {
    const items = merged([file('f1', 1)], [cmd('c1', 2)], [file('s1', 3)], [cmd('s2', 4, { slug: 'super' })]);
    const by = Object.fromEntries(items.map((i) => [i.id, [i.kind, i.from]]));
    expect(by).toEqual({ f1: ['file', 'operator'], c1: ['command', 'operator'], s1: ['file', 'super'], s2: ['command', 'super'] });
  });

  it('takes a file title and time, and a command text and time', () => {
    const [f, c] = merged([file('f1', 2)], [cmd('c1', 1)], [], []);
    expect(f).toMatchObject({ title: 'file f1', at: 2 });
    expect(f.state).toBeUndefined();
    expect(c).toMatchObject({ title: 'echo c1', at: 1, state: 'waiting' });
  });

  it('lists a closed command with its state', () => {
    const [c] = merged([], [cmd('c1', 1, { state: 'closed' })], [], []);
    expect(c).toMatchObject({ kind: 'command', state: 'closed' });
  });

  it('shows a command without its text as one to unlock', () => {
    const items = merged([], [cmd('c1', 1, { command: null, reason: null, cwd: null, locked: true })], [], [cmd('c2', 2, { command: null })]);
    expect(items.map((i) => i.title)).toEqual([LOCKED_TITLE, LOCKED_TITLE]);
    expect(LOCKED_TITLE).toBe('A command (unlock to see it)');
  });

  it('is empty for empty lists', () => {
    expect(merged([], [], [], [])).toEqual([]);
  });

  it('skips rows that are not what the server sends', () => {
    const items = merged([null as never, { id: 'x' } as never, file('f1', 1)], [7 as never], [], []);
    expect(items.map((i) => i.id)).toEqual(['f1']);
  });
});

describe('visible and keepKnown', () => {
  it('drops the command text when no unlock is held', () => {
    const [h] = visible([cmd('c1', 1)], false);
    expect(h).toMatchObject({ command: null, reason: null, cwd: null, tail: null, locked: true });
    expect(visible([cmd('c1', 1)], true)[0].command).toBe('echo c1');
  });

  it('keeps the text learnt with the unlock for a row read without it, taking the new state', () => {
    const prev = [cmd('c1', 1)];
    const next = [cmd('c1', 1, { command: null, reason: null, cwd: null, locked: true, state: 'running' }), cmd('c2', 2, { command: null, locked: true })];
    const out = keepKnown(next, prev, true);
    expect(out[0]).toMatchObject({ command: 'echo c1', reason: 'why', cwd: '/home/o', state: 'running' });
    expect(out[0].locked).toBeUndefined();
    expect(out[1].command).toBeNull();
  });

  it('keeps nothing once the unlock is gone', () => {
    const next = [cmd('c1', 1, { command: null, locked: true })];
    expect(keepKnown(next, [cmd('c1', 1)], false)[0].command).toBeNull();
  });
});

describe('keyBytes', () => {
  const s = (b: Uint8Array) => String.fromCharCode(...b);
  it('maps each key to the bytes a terminal sends', () => {
    expect(s(keyBytes('Enter'))).toBe('\r');
    expect(s(keyBytes('Ctrl-C'))).toBe('\x03');
    expect(s(keyBytes('Tab'))).toBe('\t');
    expect(s(keyBytes('Up'))).toBe('\x1b[A');
    expect(s(keyBytes('Down'))).toBe('\x1b[B');
    expect(s(keyBytes('Right'))).toBe('\x1b[C');
    expect(s(keyBytes('Left'))).toBe('\x1b[D');
  });
  it('gives a fresh array each time', () => {
    const a = keyBytes('Enter');
    a[0] = 0;
    expect(keyBytes('Enter')[0]).toBe(13);
  });
});

describe('utf8', () => {
  it('encodes ascii, accents, wide characters and emoji', () => {
    expect(Array.from(utf8('a b'))).toEqual([97, 32, 98]);
    expect(Array.from(utf8('é'))).toEqual([0xc3, 0xa9]);
    expect(Array.from(utf8('中'))).toEqual([0xe4, 0xb8, 0xad]);
    expect(Array.from(utf8('😀'))).toEqual([0xf0, 0x9f, 0x98, 0x80]);
    expect(utf8('').length).toBe(0);
  });
});

describe('viewerFor', () => {
  it('shows md as markdown, text as text, html as html', () => {
    expect(viewerFor('md', 'text/markdown; charset=utf-8')).toBe('markdown');
    expect(viewerFor('text', 'text/plain; charset=utf-8')).toBe('text');
    expect(viewerFor('html', 'text/html; charset=utf-8')).toBe('html');
  });
  it('shows an image only with an image type it knows', () => {
    for (const mime of ['image/png', 'image/jpeg', 'image/webp', 'IMAGE/GIF; x=1']) expect(viewerFor('image', mime)).toBe('image');
    expect(viewerFor('image', 'application/octet-stream')).toBe('none');
    expect(viewerFor('image', 'image/svg+xml')).toBe('none');
    expect(viewerFor('image', null)).toBe('none');
  });
  it('shows nothing for an unknown kind', () => {
    expect(viewerFor('pdf' as never, 'application/pdf')).toBe('none');
  });
});

describe('tooLarge and sizeText', () => {
  it('refuses text kinds over 2 MB, never images', () => {
    expect(TEXT_MAX).toBe(2 * 1024 * 1024);
    expect(tooLarge('text', TEXT_MAX)).toBe(false);
    expect(tooLarge('text', TEXT_MAX + 1)).toBe(true);
    expect(tooLarge('md', TEXT_MAX + 1)).toBe(true);
    expect(tooLarge('html', TEXT_MAX + 1)).toBe(true);
    expect(tooLarge('image', TEXT_MAX + 1)).toBe(false);
  });
  it('writes a size for people', () => {
    expect(sizeText(512)).toBe('512 bytes');
    expect(sizeText(2048)).toBe('2.0 KB');
    expect(sizeText(2.5 * 1024 * 1024)).toBe('2.5 MB');
  });
});

describe('withCsp', () => {
  const HEAD =
    `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'; form-action 'none'">` +
    '<meta http-equiv="x-dns-prefetch-control" content="off">' +
    '<meta charset="utf-8">' +
    '<meta name="viewport" content="width=device-width, initial-scale=1">';
  const START = '<!doctype html>' + HEAD;
  const page = (html: string) => {
    const out = withCsp(html);
    expect(out.startsWith(START)).toBe(true);
    return out.slice(START.length);
  };
  const live = /<(link|meta|base|iframe|frame|frameset|object|embed)(?=[\s/>])/i;

  it('puts our policy, charset and viewport first, with no script and no network', () => {
    const out = withCsp('<p>hi</p>');
    expect(out).toBe(START + '<p>hi</p>');
    expect(out).not.toContain('script-src');
  });
  it("always starts with our doctype and policy, dropping only a doctype at the very start", () => {
    expect(withCsp('  <!DOCTYPE html><p>x</p>')).toBe(START + '<p>x</p>');
    expect(withCsp('\uFEFF\t\n\f\r <!doctype html SYSTEM "x"><p>x</p>')).toBe(START + '<p>x</p>');
  });
  it('lets nothing of the page come before our policy', () => {
    const lead = ['\u00A0', '\v', '\u2000', '\u3000', '\uFEFF\uFEFF', 'text '];
    for (const l of lead) {
      for (const rest of ['<!doctype html><img src=//203.0.113.5/x>', '<img src=//203.0.113.5/x>']) {
        const out = withCsp(l + rest);
        expect(out.startsWith(START)).toBe(true);
        expect(out.slice(START.length)).toBe(l + rest);
      }
    }
    for (const doc of ['plain text', '<html><head><title>t</title></head><body>b</body></html>', '<body>b</body>', '<!-- c --><p>x</p>', '']) {
      expect(withCsp(doc)).toBe(START + doc);
    }
    expect(withCsp('\uFEFF<p>x</p>')).toBe(START + '\uFEFF<p>x</p>');
    expect(withCsp('\uFEFF<!doctype html><p>x</p>')).toBe(START + '<p>x</p>');
  });
  it('removes every link, meta and base of the page, whatever their spelling', () => {
    const cases = [
      '<LINK rel=preconnect href="https://203.0.113.5/">',
      '<link rel="dns-prefetch" href="//203.0.113.5">',
      '<meta http-equiv=refresh content="0;url=https://203.0.113.5/">',
      '<meta http-equiv="&#114;efresh" content="0;url=https://203.0.113.5/">',
      '<base href="https://203.0.113.5/">',
      '<Meta/>',
      '<meta\nhttp-equiv=refresh content="0;url=https://203.0.113.5/">',
      '<meta\thttp-equiv=refresh content="0;url=https://203.0.113.5/">',
      '<meta/http-equiv=refresh content="0;url=https://203.0.113.5/">',
      '<svg><link href="https://203.0.113.5/"></svg>',
    ];
    for (const c of cases) {
      const out = page(`<p>a</p>${c}<p>b</p>`);
      expect(out).not.toMatch(live);
      expect(out).not.toContain('203.0.113.5');
    }
  });
  it('removes frames, objects and embeds: a srcdoc page is not governed by the policy for its hints', () => {
    const cases = [
      '<iframe srcdoc="&lt;link rel=preconnect href=//x.203.0.113.5&gt;"></iframe>',
      '<IFRAME/srcdoc="&lt;link rel=dns-prefetch href=//203.0.113.5&gt;"></IFRAME>',
      '<iframe\nsrcdoc=\'&lt;meta http-equiv=refresh content="0;url=https://203.0.113.5/"&gt;\'>',
      '<frameset><frame src="https://203.0.113.5/"></frameset>',
      '<object data="https://203.0.113.5/x"></object>',
      '<embed src="https://203.0.113.5/x">',
    ];
    for (const c of cases) {
      const out = page(`<p>a</p>${c}<p>b</p>`);
      expect(out).not.toMatch(live);
      expect(out.toLowerCase()).not.toContain('<iframe');
      expect(out).not.toContain('203.0.113.5');
    }
    expect(page('<p>x</p><iframe srcdoc="a>b')).not.toMatch(live); // unterminated: left as text
    expect(page('<p>an iframe, a frame and <framer> stay</p>')).toBe('<p>an iframe, a frame and <framer> stay</p>');
  });
  it('removes a whole tag even with > inside a quoted value', () => {
    const out = page('<meta content="a>b" http-equiv=refresh><p>x</p>');
    expect(out).toBe('<p>x</p>');
    expect(page("<meta content='a>b' http-equiv=refresh><p>x</p>")).toBe('<p>x</p>');
  });
  it('leaves no live tag when removing one joins the text around it', () => {
    const out = page('<<meta x>meta http-equiv=refresh content="0;url=https://203.0.113.5/">');
    expect(out).not.toMatch(live);
    expect(out).not.toContain(' x>');
    const plain = page('<p>a</p><meta name="gone-attr" content="gone-value"><p>b</p>');
    expect(plain).toBe('<p>a</p><p>b</p>');
  });
  it('leaves an unterminated tag at the end as text, not live', () => {
    const out = page('<p>x</p><meta http-equiv=refresh content="0;url=https://203.0.113.5/"');
    expect(out).not.toMatch(live);
    expect(page('<p>x</p><meta content="a>b')).not.toMatch(live);
  });
  it('stays fast on a page full of unterminated openings', () => {
    const doc = '<meta "'.repeat(100_000);
    const t = Date.now();
    expect(page(doc)).not.toMatch(live);
    expect(Date.now() - t).toBeLessThan(1000);
  });
  it('shows no stray text for a normal head', () => {
    const out = page(
      '<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><meta http-equiv="Content-Security-Policy" content="default-src *">' +
        '<link rel="stylesheet" href="x.css"><title>t</title><style>p{color:red}</style></head><body><p>b</p></body></html>',
    );
    expect(out).toBe('<html><head><title>t</title><style>p{color:red}</style></head><body><p>b</p></body></html>');
    expect(out).not.toContain('&lt;');
  });
  it('leaves ordinary content alone', () => {
    const doc = '<h1>Title</h1><table><tr><td style="color:red">1</td></tr></table><img src="data:image/png;base64,AAAA"><p>metadata <linker> <basement></p>';
    expect(page(doc)).toBe(doc);
  });
  it('says what the viewer does', () => {
    expect(SAFE_HTML_LINE).toBe('Shown without scripts or network');
  });
});

describe('byteLimit', () => {
  it('caps text kinds at TEXT_MAX and images at the backend cap on a handed file', () => {
    expect(HANDED_FILE_MAX).toBe(2 * 1024 * 1024);
    for (const k of ['md', 'text', 'html'] as const) expect(byteLimit(k)).toBe(TEXT_MAX);
    expect(byteLimit('image')).toBe(HANDED_FILE_MAX);
  });
});

describe('newestRead', () => {
  const r = (seq: number, state: HandoffState) => ({ seq, made: seq * 10, state, exit: null });
  it('keeps whichever read was made last', () => {
    expect(newestRead(null, r(1, 'waiting'))).toEqual(r(1, 'waiting'));
    expect(newestRead(r(2, 'running'), r(1, 'waiting'))).toEqual(r(2, 'running'));
    expect(newestRead(r(1, 'waiting'), r(2, 'running'))).toEqual(r(2, 'running'));
  });
  it('lets a newer state read win over a command read that answers later', () => {
    const kept = newestRead(null, r(2, 'running')); // the state read, while no command was shown yet
    expect(newestRead(kept, r(1, 'waiting')).state).toBe('running'); // the command read, made first
  });
});

describe('safeParam', () => {
  it('takes ids and slugs the backend issues', () => {
    expect(safeParam('a1b2c3d4e5f6')).toBe('a1b2c3d4e5f6');
    expect(safeParam('0123456789abcdef')).toBe('0123456789abcdef');
    expect(safeParam('super')).toBe('super');
    expect(safeParam('my-flow-2')).toBe('my-flow-2');
    expect(safeParam('a'.repeat(64))).toBe('a'.repeat(64));
  });
  it('refuses anything that could change the path', () => {
    for (const v of ['..', '.', 'a/b', 'a%2Fb', '', '-a', 'a.b', 'A b', 'a'.repeat(65), 'a?b', 'a#b', 'a\\b']) {
      expect(safeParam(v)).toBeNull();
    }
  });
  it('refuses what is not one string', () => {
    expect(safeParam(['abc'])).toBeNull();
    expect(safeParam(undefined)).toBeNull();
  });
});

describe('keepFailed', () => {
  const ok = <T,>(value: T): PromiseSettledResult<T> => ({ status: 'fulfilled', value });
  const no: PromiseSettledResult<number[]> = { status: 'rejected', reason: new Error('x') };
  it('takes a fresh list', () => {
    expect(keepFailed(ok([3]), [1], true)).toEqual([3]);
  });
  it('keeps the earlier rows of a failed list for the same workflow, none for another', () => {
    expect(keepFailed(no, [1], true)).toEqual([1]);
    expect(keepFailed(no, [1], false)).toEqual([]);
  });
  it('treats an answer that is not a list as failed', () => {
    expect(keepFailed(ok({} as unknown as number[]), [1], true)).toEqual([1]);
  });
});

describe('keyRowShown', () => {
  it('shows the key row while the command waits or runs', () => {
    expect(keyRowShown('waiting')).toBe(true);
    expect(keyRowShown('running')).toBe(true);
  });
  it('hides it once the command has ended, and before it is read', () => {
    for (const state of ['exited', 'cancelled', 'closed', 'expired', null] as const) expect(keyRowShown(state)).toBe(false);
  });
});

describe('shellView', () => {
  const base = { held: true, state: 'waiting' as const, closedCode: null, ran: false, ready: true, sinceRun: null };

  it('asks to unlock while no unlock is held', () => {
    expect(shellView({ ...base, held: false, state: null }).body).toBe('locked');
  });
  it('is loading until the command is read', () => {
    expect(shellView({ ...base, state: null }).body).toBe('loading');
  });
  it('offers Run on a waiting command, pressable only once the terminal is ready, with no keys', () => {
    expect(shellView({ ...base, ready: false })).toEqual({ body: 'terminal', run: true, runEnabled: false, keys: false, hint: null });
    expect(shellView(base)).toEqual({ body: 'terminal', run: true, runEnabled: true, keys: false, hint: null });
  });
  it('gives no keys and no hint just after Run while the state read is stale', () => {
    for (const sinceRun of [null, -200, 0, 999]) {
      expect(shellView({ ...base, ran: true, sinceRun })).toEqual({ body: 'terminal', run: false, runEnabled: false, keys: false, hint: 'Starting…' });
    }
  });
  it('gives the fallback Enter only when a read 1 s after Run still says waiting', () => {
    expect(shellView({ ...base, ran: true, sinceRun: 1000 })).toEqual({
      body: 'terminal',
      run: false,
      runEnabled: false,
      keys: true,
      hint: 'It has not started: press Enter below',
    });
  });
  it('gives keys to a running command, none to an ended one', () => {
    expect(shellView({ ...base, state: 'running', ran: true, sinceRun: 100 })).toEqual({ body: 'terminal', run: false, runEnabled: false, keys: true, hint: null });
    expect(shellView({ ...base, state: 'running' }).keys).toBe(true);
    for (const state of ['exited', 'cancelled', 'closed', 'expired'] as const) {
      expect(shellView({ ...base, state, ran: true, sinceRun: 5000 })).toEqual({ body: 'terminal', run: false, runEnabled: false, keys: false, hint: null });
    }
  });
  it('never offers Run again after a 4423 remount once it was pressed', () => {
    expect(shellView({ ...base, held: false, closedCode: 4423, ran: true }).body).toBe('lapsed');
    const after = shellView({ ...base, held: true, closedCode: 4423, ran: true, ready: false, sinceRun: 20000 });
    expect(after.body).toBe('terminal');
    expect(after.run).toBe(false);
    expect(after.keys).toBe(true);
  });
  it('says the command is gone on 4404, refused on 4403', () => {
    expect(shellView({ ...base, closedCode: 4404 }).body).toBe('gone');
    expect(shellView({ ...base, held: false, closedCode: 4404 }).body).toBe('gone');
    expect(shellView({ ...base, closedCode: 4403 }).body).toBe('denied');
  });
  it('asks to unlock again after a lapse', () => {
    expect(shellView({ ...base, held: false, closedCode: 4423 })).toEqual({ body: 'lapsed', run: false, runEnabled: false, keys: false, hint: null });
  });
  it('never offers Run or keys outside the terminal', () => {
    for (const v of [shellView({ ...base, held: false }), shellView({ ...base, closedCode: 4404 })]) {
      expect(v.run || v.runEnabled || v.keys).toBe(false);
    }
  });
});
