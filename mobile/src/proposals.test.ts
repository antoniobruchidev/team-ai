import { ApiError } from './api';
import { detail, refusalText, rows, type Proposal, type Review } from './proposals';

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
        ['Workflow', 'demo'],
        ['Wants to', 'run new code in node n1'],
        ['Reach', 'the web'],
        ['Effect', 'write'],
      ]),
    );
    expect(d.markdown).toEqual(['it **needs** this']);
    expect(d.code.map((c) => c.text)).toEqual(['print(1)', 'print(2)']);
  });

  it('shows a limits change', () => {
    const d = detail(prop(1));
    expect(d.facts).toEqual(expect.arrayContaining([['Budget', '$5.00'], ['Ceiling', '$10.00']]));
    expect(d.markdown).toEqual(['more room']);
  });

  it('shows the failure of an install', () => {
    expect(detail(prop(1, { error: 'pip failed' })).facts).toEqual(expect.arrayContaining([['Error', 'pip failed']]));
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
});
