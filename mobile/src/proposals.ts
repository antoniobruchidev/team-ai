import { ApiError } from './api';

// Shapes copied from the web app's `Proposal` and `Review` (frontend/src/types.ts), reduced to the
// fields this screen reads.
export type ProposalStatus = 'pending' | 'approved' | 'rejected' | 'failed';

export interface Proposal {
  id: number;
  workflow_slug: string;
  kind: string;
  body: {
    case?: { why?: string; reach?: string; effect?: string };
    node_id?: string;
    spec?: { title?: string; code?: string };
    replaces?: number | null;
    budget_usd?: number | null;
    ceiling_usd?: number | null;
    reason?: string;
    nodes?: string[];
    title?: string;
    why?: string;
    service?: string;
    node?: string;
    profile?: string | null;
    instructions?: string;
    name?: string;
    actions?: string[];
    minutes?: number;
    server?: string;
    version?: number;
    keys?: string[];
  };
  code: string[] | null;
  status: ProposalStatus;
  reason: string | null;
  error: string | null;
  created: number;
  registry_name?: string;
  not_applied?: string;
}

export type ReviewState = 'waiting' | 'reviewing' | 'approved' | 'rejected' | 'passed' | 'returned' | 'owner';

export interface Review {
  id: number;
  kind: 'proposal' | 'write' | 'test';
  ref: number;
  slug: string;
  state: ReviewState;
  verdict: string | null;
  reasons: string[];
  flags: unknown[];
  note: string | null;
  model: string | null;
  cost: number;
  created: number;
  decided: number | null;
}

export interface Row {
  id: number;
  title: string;
  summary: string;
  workflow: string;
  /** `held`: an open review has it, the owner does not decide it. */
  state: 'yours' | 'held';
  heldText: string | null;
  /** What the reviewer wrote when it gave the proposal back. */
  note: string | null;
}

export const HELD_TEXT = 'With the reviewer';

const TITLES: Record<string, string> = {
  code: 'Code',
  node: 'Node',
  master: 'Master node',
  limits: 'Limits',
  registry: 'Registry',
  sites: 'Sites',
  group: 'Group',
  service_stop: 'Stop service',
  box_agent: 'Box agent',
  profile: 'Profile',
  deploy: 'Deploy',
  update: 'Update',
  settings_push: 'Settings push',
  remove: 'Remove',
};

/** The web app's one-line wording (`what` in Proposals.tsx and `deployWhat` in DeployApproval.tsx). */
export function summary(p: Proposal): string {
  const b = p.body ?? {};
  const slug = p.workflow_slug;
  switch (p.kind) {
    case 'deploy':
      return `deploy ${slug} v${b.version} to ${b.server}`;
    case 'update':
      return `update ${slug} on ${b.server} to v${b.version}`;
    case 'settings_push':
      return `push settings to ${slug} on ${b.server}`;
    case 'remove':
      return `remove ${slug} from ${b.server}`;
    case 'limits':
      return 'change the spending limits';
    case 'registry':
      return 'sort library nodes into the registry';
    case 'sites':
      return `Sites of ${b.service}`;
    case 'group':
      return `group ${b.nodes?.length ?? 0} nodes into ${b.title}`;
    case 'box_agent':
      return b.profile ? `give box ${b.node} the agent ${b.profile}` : `remove the agent of box ${b.node}`;
    case 'profile':
      return `profile ${b.name}: ${b.actions?.join(', ') || 'read only'}`;
    case 'service_stop':
      return b.minutes == null ? `stop service ${b.node_id}` : `stop service ${b.node_id} in ${b.minutes} min`;
    case 'master':
    case 'node':
    case 'code': {
      const { spec, replaces, node_id } = b;
      if (p.kind === 'master' && spec)
        return replaces == null
          ? `add master node ${spec.title}`
          : `change master node ${spec.title} (a new version, replacing v${replaces})`;
      if (!spec) return `run new code in node ${node_id}`;
      return replaces == null ? `add node ${spec.title}` : `change ${spec.title} (a new version, replacing v${replaces})`;
    }
    default:
      return slug;
  }
}

const OPEN: ReadonlySet<string> = new Set(['waiting', 'reviewing']);

/** What waits for the owner: the pending proposals, newest first. A proposal an open review names is
 * "held" (the reviewer has it); one whose newest review is over is the owner's again, with the
 * reviewer's note. */
export function rows(proposals: Proposal[], reviews: Review[]): Row[] {
  const newest = new Map<number, Review>();
  for (const r of reviews) {
    if (r.kind !== 'proposal') continue;
    const seen = newest.get(r.ref);
    if (!seen || r.id > seen.id) newest.set(r.ref, r);
  }
  return proposals
    .filter((p) => p.status === 'pending')
    .sort((a, b) => b.id - a.id)
    .map((p) => {
      const review = newest.get(p.id);
      const held = !!review && OPEN.has(review.state);
      const note = !held && review?.note?.trim() ? review.note.trim() : null;
      return {
        id: p.id,
        title: TITLES[p.kind] ?? p.kind,
        summary: summary(p),
        workflow: p.workflow_slug,
        state: held ? 'held' : 'yours',
        heldText: held ? HELD_TEXT : null,
        note,
      };
    });
}

const dollars = (v: number | null | undefined) => (v == null ? 'none' : `$${v.toFixed(2)}`);

export interface Detail {
  facts: [string, string][];
  /** Text the agent wrote: shown as markdown. */
  markdown: string[];
  /** Code, a diff or a command: shown in monospace. */
  code: { label: string; text: string }[];
}

/** What the detail view shows of one proposal. */
export function detail(p: Proposal): Detail {
  const b = p.body ?? {};
  const facts: [string, string][] = [
    ['Workflow', p.workflow_slug],
    ['Wants to', summary(p)],
  ];
  const markdown: string[] = [];
  const code: Detail['code'] = [];
  if (p.registry_name) facts.push(['Registry', p.registry_name]);
  if (p.kind === 'limits') {
    facts.push(['Budget', dollars(b.budget_usd)], ['Ceiling', dollars(b.ceiling_usd)]);
  } else {
    if (b.case?.reach) facts.push(['Reach', b.case.reach]);
    if (b.case?.effect) facts.push(['Effect', b.case.effect === 'write' ? 'write' : 'read']);
    if (b.case?.why) markdown.push(b.case.why);
    if (b.why) markdown.push(b.why);
    if (b.instructions) markdown.push(b.instructions);
  }
  if (b.reason) markdown.push(b.reason);
  if (b.keys?.length) facts.push(['Keys to paste', b.keys.join(', ')]);
  if (p.error) facts.push(['Error', p.error]);
  if (b.spec?.code) code.push({ label: 'Code', text: b.spec.code });
  (p.code ?? []).forEach((text, i, all) => code.push({ label: all.length > 1 ? `Code ${i + 1}` : 'Code', text }));
  return { facts, markdown, code };
}

/** The server's message as is; anything that never reached it is a network failure. */
export function refusalText(error: unknown): string {
  return error instanceof ApiError ? error.message : 'Cannot reach TeamAI';
}
