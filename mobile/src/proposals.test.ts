import { ApiError } from './api';
import { CUT_LINE, MAX_TEXT } from './markdown';
import { actions, detail, facts, testDetail, refusalText, rows, sameData, unlockedWhenAsked, type Proposal, type Review } from './proposals';

const prop = (id: number, over: Partial<Proposal> = {}): Proposal => ({
  id,
  workflow_slug: 'demo',
  kind: 'limits',
  body: { budget_usd: 5, ceiling_usd: 10, reason: 'more room' },
  code: null,
  status: 'pending',
  reason: null,
  error: null,
  created: id,
  ...over,
});

const review = (id: number, ref: number, over: Partial<Review> = {}): Review => ({
  id,
  kind: 'proposal',
  ref,
  slug: 'demo',
  state: 'reviewing',
  verdict: null,
  reasons: [],
  flags: [],
  note: null,
  model: null,
  cost: 0,
  created: id,
  decided: null,
  ...over,
});

describe('rows', () => {
  it('lists pending proposals only, newest first', () => {
    const out = rows([prop(1), prop(3), prop(2, { status: 'approved' }), prop(4, { status: 'rejected' })], []);
    expect(out.map((r) => r.id)).toEqual([3, 1]);
    expect(out.every((r) => r.state === 'yours')).toBe(true);
  });

  it('holds a proposal an open review names', () => {
    const out = rows([prop(1), prop(2)], [review(7, 2, { state: 'waiting' })]);
    expect(out.find((r) => r.id === 2)?.state).toBe('held');
    expect(out.find((r) => r.id === 2)?.heldText).toBe('With the reviewer');
    expect(out.find((r) => r.id === 1)?.state).toBe('yours');
  });

  it('ignores reviews of a write or a test with the same number', () => {
    const out = rows([prop(2)], [review(7, 2, { kind: 'write' }), review(8, 2, { kind: 'test' })]);
    expect(out[0].state).toBe('yours');
  });

  it('returns a decided review to yours with the reviewer note', () => {
    const out = rows([prop(2)], [review(7, 2, { state: 'passed', note: 'Looks risky: ask the owner' })]);
    expect(out[0].state).toBe('yours');
    expect(out[0].note).toBe('Looks risky: ask the owner');
  });

  it('judges by the newest review of the proposal', () => {
    const older = review(5, 2, { state: 'returned', note: 'old note' });
    const newer = review(9, 2, { state: 'reviewing' });
    expect(rows([prop(2)], [older, newer])[0].state).toBe('held');
    const again = review(10, 2, { state: 'passed', note: 'new note' });
    const out = rows([prop(2)], [newer, older, again]);
    expect(out[0].state).toBe('yours');
    expect(out[0].note).toBe('new note');
  });

  it('has no note when the reviewer left none', () => {
    expect(rows([prop(2)], [review(7, 2, { state: 'returned', note: '  ' })])[0].note).toBeNull();
  });

  it('lists an unknown kind with its raw kind as the title', () => {
    const out = rows([prop(1, { kind: 'brand_new' as never })], []);
    expect(out[0].title).toBe('brand_new');
  });

  it('words each kind', () => {
    const body = (kind: Proposal['kind'], b: Proposal['body'], over: Partial<Proposal> = {}) =>
      rows([prop(1, { kind, body: b, ...over })], [])[0].summary;
    expect(body('limits', {})).toBe('change the spending limits');
    expect(body('node', { spec: { title: 'Fetch' } as never, replaces: null })).toBe('add node Fetch');
    expect(body('node', { spec: { title: 'Fetch' } as never, replaces: 2 })).toBe(
      'change Fetch (a new version, replacing v2)',
    );
    expect(body('code', { node_id: 'n1' })).toBe('run new code in node n1');
    expect(body('group', { nodes: ['a', 'b'], title: 'Box' })).toBe('group 2 nodes into Box');
    expect(body('service_stop', { node_id: 'n1', minutes: 5 })).toBe('stop service n1 in 5 min');
    expect(body('service_stop', { node_id: 'n1' })).toBe('stop service n1');
    expect(body('deploy', { server: 'box1', version: 3 } as never)).toBe('deploy demo v3 to box1');
    expect(body('remove', { server: 'box1' } as never)).toBe('remove demo from box1');
    expect(body('profile', { name: 'p', actions: [] })).toBe('profile p: read only');
    expect(body('box_agent', { node: 'b', profile: null })).toBe('remove the agent of box b');
  });

  it('does not list a failed install', () => {
    // failed proposals are not listed: only pending ones are the owner's here
    expect(rows([prop(1, { status: 'failed' })], [])).toEqual([]);
  });
});

describe('detail', () => {
  it('shows the facts, the why as text and the code as code', () => {
    const d = detail(
      prop(1, {
        kind: 'code',
        body: { node_id: 'n1', case: { why: 'it **needs** this', reach: 'the web', effect: 'write' } as never },
        code: ['print(1)', 'print(2)'],
      }),
    );
    expect(d.facts).toEqual(
      expect.arrayContaining([
        { label: 'Workflow', value: 'demo' },
        { label: 'Wants to', value: 'run new code in node n1' },
        { label: 'Reach', value: 'the web' },
        { label: 'Effect', value: 'write' },
      ]),
    );
    expect(d.markdown).toEqual(['it **needs** this']);
    expect(d.code.map((c) => c.text)).toEqual(['print(1)', 'print(2)']);
  });

  it('shows a limits change', () => {
    const d = detail(prop(1));
    expect(d.facts).toEqual(expect.arrayContaining([{ label: 'Budget', value: '$5.00' }, { label: 'Ceiling', value: '$10.00' }]));
    expect(d.markdown).toEqual(['more room']);
  });

  it('shows the failure of an install', () => {
    expect(detail(prop(1, { error: 'pip failed' })).facts).toEqual(expect.arrayContaining([{ label: 'Error', value: 'pip failed' }]));
  });
});

describe('refusalText', () => {
  it('gives the server message as is', () => {
    expect(refusalText(new ApiError(409, null, 'the proposal is already decided'))).toBe(
      'the proposal is already decided',
    );
  });
  it('words a network failure', () => {
    expect(refusalText(new TypeError('Network request failed'))).toBe('Cannot reach TeamAI');
  });
  it('says a decision that timed out may have been applied, and a load that timed out did not answer', () => {
    const late = new ApiError(408, 'timeout', 'TeamAI did not answer in time');
    expect(refusalText(late, 'decision')).toBe('No answer from TeamAI: it may have been applied. Pull to refresh before trying again.');
    expect(refusalText(late)).toBe('TeamAI did not answer in time');
    expect(refusalText(new ApiError(409, null, 'already decided'), 'decision')).toBe('already decided');
  });
});

const nodeProp = (over: Partial<Proposal> = {}, body: Partial<Proposal['body']> = {}): Proposal =>
  prop(5, {
    kind: 'node',
    body: {
      case: { why: 'because', reach: 'its own box', effect: 'read' },
      spec: { title: 'Fetch', code: 'x = 1', secrets: ['API_KEY'], packages: ['requests'], network: true, lan: false } as never,
      replaces: null,
      ...body,
    },
    test: { id: 4, status: 'passed' },
    ...over,
  });

const rowOf = (p: Proposal, rs: Review[] | null = []) => rows([p], rs)[0];

const LIMITS = { budget_usd: 2, ceiling_usd: null };

describe('actions', () => {
  it('allows both for a node the owner can see in full', () => {
    const p = nodeProp();
    expect(actions(rowOf(p), p)).toEqual({ approve: true, reject: true, note: null });
    expect(actions(rowOf(prop(1)), prop(1), { limits: LIMITS })).toEqual({ approve: true, reject: true, note: null });
  });

  it.each(['deploy', 'update', 'settings_push', 'remove', 'master', 'brand_new'])(
    'leaves %s to the desktop, reject allowed',
    (kind) => {
      const p = prop(5, { kind: kind as never, body: {} });
      expect(actions(rowOf(p), p)).toEqual({ approve: false, reject: true, note: 'Decide this one on the desktop' });
    },
  );

  it('allows nothing on a held proposal', () => {
    const p = nodeProp();
    const row = rowOf(p, [review(1, 5, { state: 'reviewing' })]);
    expect(actions(row, p)).toEqual({ approve: false, reject: false, note: 'With the reviewer' });
  });

  it('allows nothing when the reviewer could not be checked', () => {
    const p = nodeProp();
    const row = rowOf(p, null);
    expect(actions(row, p)).toEqual({
      approve: false,
      reject: false,
      note: 'Could not check the reviewer: pull to try again',
    });
  });

  it('allows nothing when the row left the list or the proposal is decided', () => {
    const p = nodeProp();
    expect(actions(null, p).approve).toBe(false);
    expect(actions(null, p).reject).toBe(false);
    expect(actions(rowOf(p), { ...p, status: 'approved' })).toMatchObject({ approve: false, reject: false });
  });

  it('allows nothing while the proposal is still loading', () => {
    const p = nodeProp();
    expect(actions(rowOf(p), null)).toMatchObject({ approve: false, reject: false });
  });

  it('leaves a node with a provider service whose keys it cannot show to the desktop', () => {
    const p = nodeProp({ services: [{ id: 's', state: 'new', provider: 'acme', provider_kind: 'plain', price: 1, charge: 'hour' }] });
    expect(actions(rowOf(p), p)).toMatchObject({ approve: false, reject: true });
  });

  it('leaves a node with new providers to the desktop', () => {
    const p = nodeProp({}, { new_providers: { acme: { title: 'Acme' } } });
    expect(actions(rowOf(p), p)).toMatchObject({ approve: false, reject: true });
  });

  it('leaves a proposal whose text would be cut to the desktop', () => {
    const p = nodeProp({ code: ['x'.repeat(20_001)], body: {} as never });
    p.body = { case: { why: 'w', reach: 'r', effect: 'read' } };
    expect(actions(rowOf(p), p)).toMatchObject({ approve: false, reject: true });
  });
});

describe('facts', () => {
  const asMap = (p: Proposal) => Object.fromEntries(facts(p).map((f) => [f.label, f.value]));

  it('shows secrets, packages, network, reach and effect of a node', () => {
    expect(asMap(nodeProp())).toMatchObject({
      Workflow: 'demo',
      'Wants to': 'add node Fetch',
      Reach: 'its own box',
      Effect: 'read',
      Secrets: 'API_KEY',
      Packages: 'requests',
      Network: 'network: on',
    });
  });

  it('says none for no secrets and no packages', () => {
    const p = nodeProp({}, { spec: { title: 'T', code: '' } as never });
    expect(asMap(p)).toMatchObject({ Secrets: 'none', Packages: 'none' });
  });

  it('shows the network lines of a code proposal from its texts', () => {
    const p = prop(5, { kind: 'code', body: { node_id: 'n' }, code: ['a\nnetwork:on\nlan:on'] });
    expect(asMap(p).Network).toBe('network: on\nhome network: on');
  });

  it('shows paid services with their prices, new ones marked', () => {
    const p = nodeProp({
      services: [
        { id: 'img', title: 'Images', state: 'new', charge: 'unit', unit: 'image', price: 0.04 },
        { id: 'gpu', title: 'GPU', state: 'existing', provider_kind: 'runpod', provider: 'runpod', provider_title: 'RunPod', gpu: { type: 'RTX', count: 1 }, price: 0.69 },
        { id: 'loc', title: 'Local', state: 'existing', local: true, where: 'this machine' },
      ],
    });
    const services = asMap(p).Services;
    expect(services).toContain('Images, $0.04 per image (new service)');
    expect(services).toContain('GPU: RunPod 1× RTX, $0.69/h, started and stopped by TeamAI');
    expect(services).toContain('Local (local, this machine)');
  });

  it('shows the new family and the registry name', () => {
    const p = nodeProp({ registry_name: 'fetch[a][v2]' }, { family: 'fetch', family_description: 'gets pages' });
    expect(asMap(p)).toMatchObject({ Registry: 'fetch[a][v2]', 'New family': 'fetch: gets pages' });
  });

  it('shows the test of a node and says when there is none', () => {
    expect(asMap(nodeProp({ test: { id: 4, status: 'passed' } })).Test).toBe('#4: Passed: 0/0 outputs as expected');
    expect(asMap(nodeProp({ test: null })).Test).toBe('No test: proposed before tests were required');
    expect(asMap(nodeProp({ test: { id: 4, status: 'missing' } })).Test).toBe('#4 is no longer kept');
  });

  it('sends a replaced version to the desktop for the diff', () => {
    expect(asMap(nodeProp({}, { replaces: 2 })).Diff).toBe('The full diff is on the desktop');
    expect(asMap(nodeProp()).Diff).toBeUndefined();
  });

  it('lists the sites of a sites proposal, new and old', () => {
    const p = prop(1, { kind: 'sites', body: { service: 'svc', sites: ['a.example', 'b.example'], was: ['c.example'] } });
    expect(asMap(p)).toMatchObject({ 'New sites': 'a.example\nb.example', 'Old sites': 'c.example' });
    expect(asMap(prop(1, { kind: 'sites', body: { service: 's', sites: [] } }))['New sites']).toBe('none');
  });

  it('lists assignments and families of a registry proposal', () => {
    const p = prop(1, {
      kind: 'registry',
      body: {
        assign: { fetch: { family: 'web', variant: 'a' } },
        families: { web: 'web nodes', old: 'new text' },
        families_was: { old: 'old text' },
        was: { fetch: { family: 'net', variant: 'b' } },
      },
    });
    const m = asMap(p);
    expect(m.Assignments).toBe('fetch → web[a] (was net[b])');
    expect(m['New families']).toBe('web: web nodes');
    expect(m['Changed families']).toBe('old: "new text" (was "old text")');
  });

  it('lists the nodes of a group', () => {
    const p = prop(1, { kind: 'group', body: { nodes: ['a', 'b'], title: 'Box' } });
    expect(asMap(p)).toMatchObject({ Nodes: 'a\nb', Inside: 'Nothing inside changes: every node runs as before.' });
  });

  it('shows a box agent beside what it replaces', () => {
    const p = prop(1, { kind: 'box_agent', body: { node: 'b', profile: 'fixer', was: { profile: 'old' } as never } });
    expect(asMap(p)).toMatchObject({ Box: 'b', Profile: 'fixer (was: old)' });
    const none = prop(1, { kind: 'box_agent', body: { node: 'b', profile: null, was: null } });
    expect(asMap(none).Profile).toBe('no agent');
    const dropped = prop(1, { kind: 'box_agent', body: { node: 'b', profile: null, was: { profile: 'old' } as never } });
    expect(asMap(dropped).Profile).toBe('no agent (was: old)');
    expect(asMap(prop(1, { kind: 'box_agent', body: { node: 'b', profile: 'x' } })).Profile).toBe('x');
  });

  it('shows a profile with the actions it may and had', () => {
    const p = prop(1, { kind: 'profile', body: { name: 'p', actions: ['rerun_step'], was: ['restart_service', 'x_other'] as never } });
    const m = asMap(p);
    expect(m).toMatchObject({ Profile: 'p', May: 'Rerun a step', Had: 'Restart its service\nx_other' });
    expect(asMap(prop(1, { kind: 'profile', body: { name: 'p', actions: [] } })).Had).toBe('a new profile');
    expect(m.Reads).toBe("Every profile can read its box's runs, logs, inside and service logs.");
  });

  it('shows a service stop', () => {
    const p = prop(1, { kind: 'service_stop', body: { node_id: 'n1', run_id: 'abcdef123', minutes: 5 } });
    expect(asMap(p)).toMatchObject({ Service: 'n1', Run: '#abcdef', Stops: '5 min after you approve' });
  });

  it('shows limits as they are proposed', () => {
    expect(asMap(prop(1))).toMatchObject({ Budget: '$5.00', Ceiling: '$10.00' });
  });

  it('shows the error of a failed install', () => {
    expect(asMap(prop(1, { error: 'pip failed' })).Error).toBe('pip failed');
  });

  it('shows no keys to paste', () => {
    const p = prop(1, { kind: 'settings_push', body: { server: 's', keys: ['K'] } });
    expect(facts(p).map((f) => f.label)).not.toContain('Keys to paste');
  });
});

describe('sameData', () => {
  it('is true for equal lists and false for a changed one', () => {
    expect(sameData([prop(1)], [prop(1)])).toBe(true);
    expect(sameData([prop(1)], [prop(1, { error: 'x' })])).toBe(false);
    expect(sameData([prop(1)], [])).toBe(false);
  });
});

describe('fix round 2', () => {
  const asMap = (p: Proposal, ctx?: Parameters<typeof facts>[1]) =>
    Object.fromEntries(facts(p, ctx).map((f) => [f.label, f.value]));
  const conflict = (existing: object, over: object = {}) => ({
    id: 's',
    title: 'S',
    state: 'conflict' as const,
    provider: 'runpod',
    provider_kind: 'runpod' as const,
    existing,
    ...over,
  });

  it('leaves a conflicting service whose existing entry uses a provider to the desktop', () => {
    const p = nodeProp({ services: [conflict({ provider: 'acme', price: 1, charge: 'hour' })] });
    expect(actions(rowOf(p), p)).toMatchObject({ approve: false, reject: true, note: 'Decide this one on the desktop' });
  });

  it('allows a conflicting service whose existing entry has no provider', () => {
    const p = nodeProp({ services: [conflict({ price: 1, charge: 'hour', key: 'K' }, { provider: null, provider_kind: null })] });
    expect(actions(rowOf(p), p).approve).toBe(true);
    expect(asMap(p).Secrets).toContain('K (service s)');
  });

  it('shows limits as now → proposed', () => {
    expect(asMap(prop(1), { limits: { budget_usd: 2, ceiling_usd: null } })).toMatchObject({
      Budget: '$2.00 → $5.00',
      Ceiling: 'none → $10.00',
    });
    expect(asMap(prop(1))).toMatchObject({ Budget: '$5.00' });
  });

  it('withholds Approve on limits until the current limits are read', () => {
    const p = prop(1);
    const note = 'Could not read the current limits: pull to try again';
    // still loading: no failure is claimed
    expect(actions(rowOf(p), p)).toEqual({ approve: false, reject: true, note: 'Reading the current limits…' });
    expect(actions(rowOf(p), p, { limits: undefined }).note).toBe('Reading the current limits…');
    expect(actions(rowOf(p), p, { limits: null })).toEqual({ approve: false, reject: true, note });
    expect(actions(rowOf(p), p, { limits: LIMITS }).approve).toBe(true);
  });

  const full = {
    id: 9,
    status: 'passed',
    inputs: { q: 'hi' },
    expected: { out: { equals: 1 }, txt: { contains: 'a' }, '(sites)': { present: true } },
    checks: [
      { output: 'out', expected: { equals: 1 }, actual: 1, ok: true },
      { output: 'txt', expected: { contains: 'a' }, actual: 'zzz', ok: false, note: 'no a' },
      { output: '(sites)', expected: {}, actual: ['evil.example'], ok: false },
    ],
    reached: [{ host: 'api.example', connections: 2, bytes_up: 9, bytes_down: 2048, refused: 1 }, { host: 'evil.example', refused: 3 }],
    granted: null,
    written: { out: [{ name: 'a.txt', size: 10 }, { more: 4 }] },
    log: 'line one',
    cost: 0.25,
  };

  it('shows what the test did', () => {
    const p = nodeProp({ test: full as never });
    const m = asMap(p);
    expect(m.Test).toBe('#9: Passed: 1/2 outputs as expected');
    expect(m['Test checks']).toBe('out: equals 1: matched\ntxt: contains "a": did not match (no a)');
    expect(m['Test reached']).toBe(
      'api.example 2 connections, up 9 B, down 2.0 KB (refused 1 time)\nevil.example refused 3 times ✗ unexpected',
    );
    expect(m['Test wrote']).toBe('out: a.txt 10 B, and 4 more');
    expect(m['Test cost']).toBe('$0.25');
    const d = detail(p);
    expect(d.code.map((c) => c.label)).toEqual(expect.arrayContaining(['Test inputs', 'Test outputs', 'Test log']));
    expect(d.code.find((c) => c.label === 'Test inputs')?.text).toBe(JSON.stringify({ q: 'hi' }, null, 2));
    expect(d.code.find((c) => c.label === 'Test outputs')?.text).toContain('out: 1');
    expect(d.code.find((c) => c.label === 'Test log')?.text).toBe('line one');
  });

  it('says sites were not recorded', () => {
    expect(asMap(nodeProp({ test: { id: 1, status: 'passed', reached: null } as never }))['Test reached']).toBe(
      'not recorded: approved network',
    );
    expect(asMap(nodeProp({ test: { id: 1, status: 'passed', reached: [] } as never }))['Test reached']).toBe('no sites reached');
  });

  it('shows the error of a test that did not finish', () => {
    expect(asMap(nodeProp({ test: { id: 1, status: 'error', error: 'boom' } as never })).Test).toBe('#1: Error: boom');
  });

  it('withholds Approve on a node whose test was not read', () => {
    const p = nodeProp({ test: undefined });
    expect(actions(rowOf(p), p)).toEqual({
      approve: false,
      reject: true,
      note: 'Could not read the test: pull to try again',
    });
  });

  it('testDetail is empty when the proposal carries no test field', () => {
    expect(testDetail(nodeProp({ test: undefined }))).toEqual({ facts: [], code: [] });
  });

  it('leaves a proposal with a too long reason to the desktop', () => {
    const p = nodeProp({}, { why: 'w'.repeat(MAX_TEXT + 1) });
    expect(actions(rowOf(p), p)).toMatchObject({ approve: false, reject: true });
  });

  it('leaves a proposal with a too long fact or test text to the desktop', () => {
    const big = 'x'.repeat(MAX_TEXT + 1);
    const a = nodeProp({ test: { id: 1, status: 'passed', log: big } as never });
    expect(actions(rowOf(a), a).approve).toBe(false);
    const g = prop(1, { kind: 'group', body: { nodes: [big], title: 'T' } });
    expect(actions(rowOf(g), g).approve).toBe(false);
    expect(CUT_LINE).toContain('cut here');
  });
});

describe('unlockedWhenAsked', () => {
  // The server's words: LOCKED_FOLDER in backend/app/api/proposals.py.
  const locked = () => new ApiError(403, null, 'From another device that needs the shell password: unlock the shell here first.');
  const shell = (...answers: boolean[]) => ({ ensure: jest.fn(async () => answers.shift() ?? false), lapsed: jest.fn() });

  it('asks for the password only when the server wants it', async () => {
    const s = shell(true);
    const send = jest.fn(async (unlock: boolean) => (unlock ? 'done' : Promise.reject(locked())));
    await expect(unlockedWhenAsked(send, s)).resolves.toBe('done');
    expect(send.mock.calls).toEqual([[false], [true]]);
    const plain = shell();
    await expect(unlockedWhenAsked(async () => 'done', plain)).resolves.toBe('done');
    expect(plain.ensure).not.toHaveBeenCalled();
  });

  it('asks again when the unlock it held had ended, once', async () => {
    const s = shell(true, true);
    const send = jest.fn(async () => Promise.reject(locked()));
    await expect(unlockedWhenAsked(send, s)).rejects.toThrow('shell password');
    expect(send).toHaveBeenCalledTimes(3);
    expect(s.lapsed).toHaveBeenCalledTimes(1);
  });

  it('sends nothing more when the sheet is closed, and passes other refusals on', async () => {
    await expect(unlockedWhenAsked(async () => Promise.reject(locked()), shell(false))).resolves.toBeNull();
    await expect(unlockedWhenAsked(async () => Promise.reject(new ApiError(409, null, 'decided')), shell(true))).rejects.toThrow('decided');
  });
});
