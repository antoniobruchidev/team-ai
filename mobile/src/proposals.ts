import { ApiError } from './api';
import { isCut } from './markdown';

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
    sites?: string[];
    node?: string;
    profile?: string | null;
    instructions?: string;
    name?: string;
    actions?: string[];
    minutes?: number;
    server?: string;
    version?: number;
    keys?: string[];
    run_id?: string;
    family?: string;
    family_description?: string;
    new_providers?: Record<string, unknown>;
    assign?: Record<string, { family: string; variant: string }>;
    families?: Record<string, string>;
    families_was?: Record<string, string>;
    /** A registry proposal: what each name was. A sites or profile proposal: the old list. A box agent proposal: the old agent. */
    was?: Record<string, { family: string; variant: string }> | string[] | { profile?: string } | null;
  };
  code: string[] | null;
  status: ProposalStatus;
  reason: string | null;
  error: string | null;
  created: number;
  registry_name?: string;
  not_applied?: string;
  services?: ProposalService[];
  test?: { id: number; status: string } | null;
}

export interface ServiceFields {
  title?: string;
  charge?: 'hour' | 'unit';
  unit?: string | null;
  per?: number;
  price?: number | null;
  key?: string | null;
  provider?: string | null;
  gpu?: { type: string; count: number } | null;
}

export interface ProposalService extends ServiceFields {
  id: string;
  state: 'existing' | 'new' | 'conflict';
  existing?: ServiceFields;
  note?: string;
  provider_kind?: 'plain' | 'runpod' | null;
  provider_title?: string | null;
  provider_state?: 'existing' | 'new' | null;
  sites?: string[];
  local?: boolean;
  where?: string;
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
  /** False when the reviews could not be read: whether the reviewer holds it is not known. */
  checked: boolean;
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
export function rows(proposals: Proposal[], reviews: Review[] | null): Row[] {
  const newest = new Map<number, Review>();
  for (const r of reviews ?? []) {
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
        checked: reviews !== null,
      };
    });
}

/** `$5.00`, `$0.000123`: two decimals at least, six at most, like the web's `dollars`. */
export function dollars(v: number): string {
  const [whole, frac = ''] = v.toFixed(6).split('.');
  const trimmed = frac.replace(/0+$/, '').padEnd(2, '0');
  return `$${whole.replace(/\B(?=(\d{3})+(?!\d))/g, ',')}.${trimmed}`;
}

const money = (v: number | null | undefined) => (v == null ? 'none' : dollars(v));

function servicePrice(s: ServiceFields): string {
  if (s.price === null || s.price === undefined) return 'no price';
  if (s.charge === 'hour') return `${dollars(s.price)} per hour`;
  const per = s.per !== undefined && s.per !== 1 ? `${s.per} ` : '';
  return `${dollars(s.price)} per ${per}${s.unit ?? 'unit'}`;
}

const CONFLICT_NOTE = 'exists already; the node will use the existing price';

function serviceLine(s: ProposalService): string {
  const name = s.title || s.id;
  const provider = `${s.provider_title || s.provider}${s.provider_state === 'new' ? ' (new)' : ''}`;
  if (s.state === 'conflict') {
    const existing = s.existing ? `; existing: ${servicePrice(s.existing)}` : '';
    return `${name}: ${s.note ?? CONFLICT_NOTE}; proposed: ${servicePrice(s)}${existing}`;
  }
  let line: string;
  if (s.provider_kind === 'runpod') {
    const price = s.price == null ? 'no price, cannot start pods' : `${dollars(s.price)}/h, started and stopped by TeamAI`;
    line = `${name}: ${provider} ${s.gpu?.count ?? 1}× ${s.gpu?.type ?? ''}, ${price}`;
  } else if (s.local) {
    line = `${name} (${s.where ? `local, ${s.where}` : 'local'})`;
  } else {
    line = s.charge !== undefined ? `${name}, ${servicePrice(s)}${s.provider_kind ? `, provider ${provider}` : ''}` : name;
  }
  if (s.state === 'new') line += ' (new service)';
  if (s.sites !== undefined) line += `; sites: ${s.sites.join(', ') || 'none'}`;
  return line;
}

/** The keys a service hands the node that need no provider catalogue to name. */
const serviceKeys = (services: ProposalService[]): string[] =>
  services.flatMap((s) => {
    const f = s.state === 'conflict' ? (s.existing ?? s) : s;
    return !f.provider && f.key ? [`${f.key} (service ${s.id})`] : [];
  });

function networkLines(network?: boolean, lan?: boolean, hostPorts?: number[]): string[] {
  if (!network) return [];
  const lines = lan ? ['network: on', 'home network: on'] : ['network: on'];
  return hostPorts?.length ? [...lines, `this machine's ports: ${hostPorts.join(', ')}`] : lines;
}

const networkOfTexts = (texts: string[] | null | undefined): string[] => {
  const lines = (texts ?? []).flatMap((t) => t.split('\n'));
  return networkLines(lines.includes('network:on'), lines.includes('lan:on'));
};

const ACTION_LABELS: Record<string, string> = {
  rerun_step: 'Rerun a step',
  run_tests: "Run the box's tests",
  restart_service: 'Restart its service',
  stop_service: 'Stop its service',
};
const EVERY_PROFILE_READS = "Every profile can read its box's runs, logs, inside and service logs.";
const actionLines = (a: string[]) => (a.length ? a.map((x) => ACTION_LABELS[x] ?? x).join('\n') : 'read only');
const list = (items: string[] | undefined) => (items?.length ? items.join(', ') : 'none');
const lines = (items: string[]) => (items.length ? items.join('\n') : 'none');

export interface Fact {
  label: string;
  value: string;
}

/** What the detail view shows of one proposal, as plain data: the web's labels and wording. */
export function facts(p: Proposal): Fact[] {
  const b = p.body ?? {};
  const out: Fact[] = [
    { label: 'Workflow', value: p.workflow_slug },
    { label: 'Wants to', value: summary(p) },
  ];
  const add = (label: string, value: string) => out.push({ label, value });
  switch (p.kind) {
    case 'limits':
      add('Budget', money(b.budget_usd));
      add('Ceiling', money(b.ceiling_usd));
      break;
    case 'registry': {
      const assign = Object.entries(b.assign ?? {});
      const was = (b.was && !Array.isArray(b.was) ? b.was : {}) as Record<string, { family: string; variant: string }>;
      add(
        'Assignments',
        lines(
          assign.map(
            ([name, a]) => `${name} → ${a.family}[${a.variant}]${name in was ? ` (was ${was[name].family}[${was[name].variant}])` : ''}`,
          ),
        ),
      );
      const families = Object.entries(b.families ?? {});
      const before = b.families_was ?? {};
      const fresh = families.filter(([f]) => !(f in before));
      const changed = families.filter(([f]) => f in before);
      if (fresh.length) add('New families', fresh.map(([f, d]) => `${f}: ${d}`).join('\n'));
      if (changed.length) add('Changed families', changed.map(([f, d]) => `${f}: "${d}" (was "${before[f]}")`).join('\n'));
      break;
    }
    case 'sites':
      add('New sites', lines(b.sites ?? []));
      add('Old sites', lines(Array.isArray(b.was) ? (b.was as string[]) : []));
      break;
    case 'group':
      add('Nodes', lines(b.nodes ?? []));
      add('Inside', 'Nothing inside changes: every node runs as before.');
      break;
    case 'box_agent': {
      const now = b.profile ?? 'no agent';
      add('Box', b.node ?? '');
      const known = 'was' in b;
      const w = b.was && typeof b.was === 'object' && !Array.isArray(b.was) ? (b.was as { profile?: string }).profile : undefined;
      const before = w ?? 'no agent';
      add('Profile', known && before !== now ? `${now} (was: ${before})` : now);
      if (!b.profile) add('Instructions', 'none');
      break;
    }
    case 'profile': {
      add('Profile', b.name ?? '');
      add('May', actionLines(b.actions ?? []));
      add('Had', Array.isArray(b.was) ? actionLines(b.was as string[]) : 'a new profile');
      add('Reads', EVERY_PROFILE_READS);
      break;
    }
    case 'service_stop':
      add('Service', b.node_id ?? '');
      add('Run', b.run_id ? `#${b.run_id.slice(0, 6)}` : '–');
      add('Stops', b.minutes == null ? 'not given' : `${b.minutes} min after you approve`);
      break;
    case 'node':
    case 'code': {
      const spec = b.spec as
        | { secrets?: string[]; packages?: string[]; network?: boolean; lan?: boolean; host_ports?: number[] }
        | undefined;
      const services = p.services ?? [];
      if (p.registry_name) add('Registry', p.registry_name);
      if (b.family && b.family_description) add('New family', `${b.family}: ${b.family_description}`);
      add('Reach', b.case?.reach ?? '');
      add('Effect', b.case?.effect === 'write' ? 'write' : 'read');
      add('Secrets', list([...(spec?.secrets ?? []), ...serviceKeys(services)]));
      add('Packages', list(spec?.packages));
      const net = spec ? networkLines(spec.network, spec.lan, spec.host_ports) : networkOfTexts(p.code);
      if (net.length) add('Network', net.join('\n'));
      if (services.length) add('Services', services.map(serviceLine).join('\n'));
      if (p.kind === 'node' && p.test !== undefined) {
        const t = p.test;
        add('Test', t === null ? 'No test: proposed before tests were required' : t.status === 'missing' ? `#${t.id} is no longer kept` : `#${t.id}: ${t.status}`);
      }
      if (b.replaces != null) add('Diff', 'The full diff is on the desktop');
      break;
    }
    default:
      break;
  }
  if (p.error) add('Error', p.error);
  return out;
}

export interface Detail {
  facts: Fact[];
  /** Text the agent wrote: shown as markdown. */
  markdown: string[];
  /** Code, a diff or a command: shown in monospace. */
  code: { label: string; text: string }[];
}

/** What the detail view shows of one proposal. */
export function detail(p: Proposal): Detail {
  const b = p.body ?? {};
  const markdown: string[] = [];
  const code: Detail['code'] = [];
  if (b.case?.why) markdown.push(b.case.why);
  if (b.why) markdown.push(b.why);
  if (b.reason) markdown.push(b.reason);
  if (p.kind === 'box_agent' && b.profile && b.instructions !== undefined) {
    code.push({ label: 'Instructions', text: b.instructions || 'none' });
  }
  if (b.spec?.code) code.push({ label: 'Code', text: b.spec.code });
  (p.code ?? []).forEach((text, i, all) => code.push({ label: all.length > 1 ? `Code ${i + 1}` : 'Code', text }));
  return { facts: facts(p), markdown, code };
}

export const DESKTOP_NOTE = 'Decide this one on the desktop';
export const UNCHECKED_NOTE = 'Could not check the reviewer: pull to try again';
const SHOWN_IN_FULL = new Set(['code', 'node', 'limits', 'registry', 'sites', 'group', 'service_stop', 'box_agent', 'profile']);

/** Whether the phone shows everything the owner needs to decide this proposal. */
function shownInFull(p: Proposal): boolean {
  if (!SHOWN_IN_FULL.has(p.kind)) return false;
  const b = p.body ?? {};
  if (b.new_providers && Object.keys(b.new_providers).length) return false;
  // A provider's key names come from Settings, which the phone does not read: RunPod's key is TeamAI's own.
  const needsCatalogue = (p.services ?? []).some((s) => {
    const f = s.state === 'conflict' ? (s.existing ?? s) : s;
    return !!f.provider && s.provider_kind !== 'runpod';
  });
  if (needsCatalogue) return false;
  const d = detail(p);
  return !d.markdown.some(isCut) && !d.code.some((c) => isCut(c.text));
}

export interface Actions {
  approve: boolean;
  reject: boolean;
  note: string | null;
}

/** What the owner may do with a proposal from the phone. Nothing is decided blind: not while the
 * reviewer may hold it, and Approve only for what the detail shows in full. */
export function actions(row: Row | null, proposal: Proposal | null): Actions {
  const none = (note: string | null): Actions => ({ approve: false, reject: false, note });
  if (!row || !proposal) return none(null);
  if (!row.checked) return none(UNCHECKED_NOTE);
  if (row.state === 'held') return none(row.heldText);
  if (proposal.status !== 'pending') return none(null);
  if (!shownInFull(proposal)) return { approve: false, reject: true, note: DESKTOP_NOTE };
  return { approve: true, reject: true, note: null };
}

/** Whether a poll brought the same data as before (so state need not change). */
export const sameData = (a: unknown, b: unknown): boolean => JSON.stringify(a) === JSON.stringify(b);

/** The server's message as is; anything that never reached it is a network failure. */
export function refusalText(error: unknown): string {
  return error instanceof ApiError ? error.message : 'Cannot reach TeamAI';
}
