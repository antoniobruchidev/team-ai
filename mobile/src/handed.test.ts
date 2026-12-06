import {
  LOCKED_TITLE,
  TEXT_MAX,
  keepKnown,
  keyBytes,
  merged,
  shellView,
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
  const META = /^<meta http-equiv="Content-Security-Policy" content="default-src 'none'; [^"]*">/;
  it('puts the policy first, with no script and no network', () => {
    const out = withCsp('<p>hi</p>');
    expect(out).toMatch(META);
    expect(out).toContain("default-src 'none'");
    expect(out).not.toContain('script-src');
    expect(out).toContain("base-uri 'none'");
    expect(out).toContain("form-action 'none'");
    expect(out.endsWith('<p>hi</p>')).toBe(true);
  });
  it('keeps a leading doctype first', () => {
    const out = withCsp('  <!DOCTYPE html><html><head><meta http-equiv="Content-Security-Policy" content="default-src *"></head></html>');
    expect(out.startsWith('  <!DOCTYPE html><meta http-equiv="Content-Security-Policy"')).toBe(true);
  });
});

describe('shellView', () => {
  const base = { held: true, state: 'waiting' as const, closedCode: null, ran: false };

  it('asks to unlock while no unlock is held', () => {
    expect(shellView({ ...base, held: false, state: null }).body).toBe('locked');
  });
  it('is loading until the command is read', () => {
    expect(shellView({ ...base, state: null }).body).toBe('loading');
  });
  it('offers Run only on a waiting command not yet run, and no keys before it', () => {
    expect(shellView(base)).toEqual({ body: 'terminal', run: true, keys: false });
    expect(shellView({ ...base, ran: true })).toEqual({ body: 'terminal', run: false, keys: true });
  });
  it('gives keys to a running command, none to an ended one', () => {
    expect(shellView({ ...base, state: 'running' })).toEqual({ body: 'terminal', run: false, keys: true });
    for (const state of ['exited', 'cancelled', 'closed', 'expired'] as const) {
      expect(shellView({ ...base, state, ran: true })).toEqual({ body: 'terminal', run: false, keys: false });
    }
  });
  it('says the command is gone on 4404, refused on 4403', () => {
    expect(shellView({ ...base, closedCode: 4404 }).body).toBe('gone');
    expect(shellView({ ...base, held: false, closedCode: 4404 }).body).toBe('gone');
    expect(shellView({ ...base, closedCode: 4403 }).body).toBe('denied');
  });
  it('asks to unlock again after a lapse, and shows the terminal once one is held again', () => {
    expect(shellView({ ...base, held: false, closedCode: 4423 })).toEqual({ body: 'lapsed', run: false, keys: false });
    expect(shellView({ ...base, held: true, closedCode: 4423 }).body).toBe('terminal');
  });
  it('never offers Run or keys outside the terminal', () => {
    for (const body of [shellView({ ...base, held: false }), shellView({ ...base, closedCode: 4404 })]) {
      expect(body.run || body.keys).toBe(false);
    }
  });
});
