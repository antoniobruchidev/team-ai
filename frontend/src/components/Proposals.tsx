import { Fragment, useEffect, useState } from 'react'
import { ApiError, api } from '../api/client'
import { useApprovals } from '../store/approvals'
import { useWorkflow } from '../store/workflow'
import type { BoxAgent, LibrarySpec, MasterDraft, Proposal, ProposalService, ProviderFields, ServicesResponse, TestRecord } from '../types'
import CodeEditor from './CodeEditor'
import { DeployApproval, deployWhat, isDeployKind } from './DeployApproval'
import { lineDiff } from './lineDiff'
import { NetworkLines, networkLines, networkLinesOfTexts } from './NetworkLines'
import { dollars, servicePrice } from './settings/prices'
import { ACTION_LABELS, EVERY_PROFILE_READS } from './settings/AgentsTab'
import { shortId } from './runpanel/format'
import TestResults from './TestResults'
import { useServices } from '../store/services'

const POLL_MS = 15_000
export const UNREVIEWED = 'Unreviewed code. Its outputs and log go back to the Operator.'
export const CONFLICT_NOTE = 'exists already; the node will use the existing price'
const message = (err: unknown) => (err instanceof Error ? err.message : String(err))

export function SideBySide({ before, after, from, to }: { before: string; after: string; from: string; to: string }) {
  const rows = lineDiff(before, after)
  return (
    <div className="pp-diff" role="table" aria-label="Code changes">
      <div className="pp-diff-head">{from}</div>
      <div className="pp-diff-head">{to}</div>
      {rows.map((r, k) => (
        <div key={k} className="pp-diff-row" role="row">
          <pre className={`pp-diff-cell${r.kind === 'del' ? ' pp-del' : ''}${r.left === null ? ' pp-gap' : ''}`}>{r.left ?? ''}</pre>
          <pre className={`pp-diff-cell${r.kind === 'add' ? ' pp-add' : ''}${r.right === null ? ' pp-gap' : ''}`}>{r.right ?? ''}</pre>
        </div>
      ))}
    </div>
  )
}

const lineCount = (text: string) => text.split('\n').length

export function ReadOnlyCode({ text }: { text: string }) {
  return <CodeEditor value={text} language="python" onChange={() => {}} readOnly height={Math.min(320, 20 + lineCount(text) * 18)} />
}

type Replaced = LibrarySpec | 'failed' | null

/** The replaced version of a new-version proposal (null while loading, or when it replaces nothing). */
function useReplaced(proposal: Proposal | null): Replaced {
  const spec = proposal?.kind === 'master' ? undefined : proposal?.body.spec // a master's drafts load their own
  const replaces = proposal?.body.replaces
  const [old, setOld] = useState<Replaced>(null)
  useEffect(() => {
    if (!spec || replaces == null) return
    let live = true
    api
      .libraryVersion(spec.name, replaces)
      .then((v) => live && setOld(v.spec))
      .catch(() => live && setOld('failed'))
    return () => {
      live = false
    }
  }, [spec?.name, replaces]) // eslint-disable-line react-hooks/exhaustive-deps
  return old
}

/** The code of a proposal: texts for a code proposal; a node's source, or its diff against the replaced version. */
function Code({ proposal, old }: { proposal: Proposal; old: Replaced }) {
  const spec = proposal.body.spec
  const replaces = proposal.body.replaces
  if (!spec) {
    return (
      <>
        {(proposal.code ?? []).map((text, k) => (
          <ReadOnlyCode key={k} text={text} />
        ))}
      </>
    )
  }
  if (replaces == null) return <ReadOnlyCode text={spec.code} />
  if (old === null) return <div className="insp-muted">loading the replaced version…</div>
  if (old === 'failed') {
    return (
      <>
        <div className="sf-error">The replaced version could not be loaded; showing the new code only.</div>
        <ReadOnlyCode text={spec.code} />
      </>
    )
  }
  return <SideBySide before={old.code} after={spec.code} from={`v${replaces} (replaced)`} to="new version" />
}

const list = (items: string[]) => items.join(', ') || 'none'

/** One version a draft's code is compared with, beside the draft. */
function DraftDiff({ name, code, group, many }: { name: string; code: string; group: MasterDraft['against'][number]; many: boolean }) {
  const [old, setOld] = useState<Replaced>(null)
  const { version } = group
  useEffect(() => {
    let live = true
    api
      .libraryVersion(name, version)
      .then((v) => live && setOld(v.spec))
      .catch(() => live && setOld('failed'))
    return () => {
      live = false
    }
  }, [name, version])
  const from = `v${version} (${group.source === 'box' ? 'in this box' : 'latest'})${many ? ` at ${group.paths.join(', ')}` : ''}`
  if (old === null) return <div className="insp-muted">loading the replaced version…</div>
  if (old === 'failed') {
    return (
      <>
        <div className="sf-error">{`${from} could not be loaded; showing the new code only.`}</div>
        <ReadOnlyCode text={code} />
      </>
    )
  }
  return <SideBySide before={old.code} after={code} from={from} to="new draft" />
}

/** One draft inside a master proposal: its grants as a node proposal shows them, then its code,
 * beside each version it is compared with, or whole for a new name. */
function DraftCode({ draft, spec }: { draft: MasterDraft; spec: LibrarySpec | undefined }) {
  const catalog = useServices((s) => s.data?.providers)
  const label = `Draft ${draft.key} at ${draft.paths.join(', ') || 'nowhere'}: publishes ${draft.registry_name}`
  if (!spec) {
    return (
      <section aria-label={label}>
        <div className="out-port-name">{label}</div>
        <div className="sf-error">This draft has no code in the proposal: do not approve what you cannot read.</div>
      </section>
    )
  }
  const providers: Record<string, ProviderFields> = Object.fromEntries((catalog ?? []).map((p) => [p.id, p]))
  const services = draft.services ?? []
  return (
    <section aria-label={label}>
      <div className="out-port-name">{label}</div>
      <dl className="pp-facts">
        <dt>Effect</dt>
        <dd aria-label="Effect">{spec.effect === 'write' ? 'write' : 'read'}</dd>
        <dt>Secrets</dt>
        <dd aria-label="Secrets">{list([...(spec.secrets ?? []), ...serviceKeys(services, providers)])}</dd>
        <dt>Packages</dt>
        <dd aria-label="Packages">{list(spec.packages ?? [])}</dd>
      </dl>
      {draft.limits && <div>{draft.limits}</div>}
      {draft.time_limit && <div>{draft.time_limit}</div>}
      <NetworkLines lines={networkLines(spec.network, spec.lan, spec.host_ports)} />
      {!!services.length && <Services services={services} />}
      <div className="pp-code">
        {draft.against.length ? (
          draft.against.map((g) => (
            <DraftDiff key={`${g.source}:${g.version}`} name={draft.name} code={spec.code} group={g} many={draft.against.length > 1} />
          ))
        ) : (
          <ReadOnlyCode text={spec.code} />
        )}
      </div>
    </section>
  )
}

/** The code of every draft inside a master proposal: approving publishes each as a node version. */
function MasterDrafts({ proposal }: { proposal: Proposal }) {
  const specs = proposal.body.spec?.drafts ?? {}
  return (
    <>
      {(proposal.drafts ?? []).map((d) => (
        <DraftCode key={d.key} draft={d} spec={specs[d.key]} />
      ))}
    </>
  )
}

/** Every key the node's services hand it: `KEY (provider id)` once per plain provider, else
 * `KEY (service id)`; for a conflict the existing service's. A RunPod provider's key is never
 * one: TeamAI holds it. `providers` maps a provider id to its fields (Settings, then the proposal's new ones). */
function serviceKeys(services: ProposalService[] = [], providers: Record<string, ProviderFields> = {}): string[] {
  const names: string[] = []
  for (const s of services) {
    const fields = s.state === 'conflict' ? (s.existing ?? s) : s
    let name: string | null = null
    if (fields.provider) {
      const p = providers[fields.provider]
      const kind = (s.state === 'conflict' ? null : s.provider_kind) ?? p?.kind
      if (kind !== 'runpod' && p?.key) name = `${p.key} (provider ${fields.provider})`
    } else if (fields.key) {
      name = `${fields.key} (service ${s.id})`
    }
    if (name && !names.includes(name)) names.push(name)
  }
  return names
}

/** "was: …" next to a fact that differs from the replaced version. */
function Was({ now, before }: { now: string; before: string | undefined }) {
  return before !== undefined && before !== now ? <span className="pp-was"> was: {before}</span> : null
}

function what(p: Proposal): string {
  if (isDeployKind(p.kind)) return deployWhat(p)
  if (p.kind === 'limits') return 'change the spending limits'
  if (p.kind === 'registry') return 'sort library nodes into the registry'
  if (p.kind === 'sites') return `Sites of ${p.body.service}`
  if (p.kind === 'group') return `group ${p.body.nodes?.length ?? 0} nodes into ${p.body.title}`
  if (p.kind === 'box_agent')
    return p.body.profile ? `give box ${p.body.node} the agent ${p.body.profile}` : `remove the agent of box ${p.body.node}`
  if (p.kind === 'profile') return `profile ${p.body.name}: ${p.body.actions?.join(', ') || 'read only'}`
  if (p.kind === 'service_stop')
    return p.body.minutes == null ? `stop service ${p.body.node_id}` : `stop service ${p.body.node_id} in ${p.body.minutes} min`
  const { spec, replaces, node_id } = p.body
  if (p.kind === 'master' && spec)
    return replaces == null
      ? `add master node ${spec.title}`
      : `change master node ${spec.title} (a new version, replacing v${replaces})`
  if (!spec) return `run new code in node ${node_id}`
  return replaces == null ? `add node ${spec.title}` : `change ${spec.title} (a new version, replacing v${replaces})`
}

const providerName = (s: ProposalService) => `${s.provider_title || s.provider}${s.provider_state === 'new' ? ' (new)' : ''}`
const providerSuffix = (s: ProposalService) => (s.provider_kind ? `, provider ${providerName(s)}` : '')
/** `RunPod 1× NVIDIA GeForce RTX 4090, $0.69/h, started and stopped by TeamAI`. */
const runpodLine = (s: ProposalService) =>
  `${providerName(s)} ${s.gpu?.count ?? 1}× ${s.gpu?.type ?? ''}, ${
    s.price == null ? 'no price, cannot start pods' : `${dollars(s.price)}/h, started and stopped by TeamAI`
  }`

/** Each declared service with its price: a new one is added to Settings on approval; a conflicting one keeps the existing price. */
function Services({ services }: { services: ProposalService[] }) {
  return (
    <div className="pp-services">
      <div className="pp-services-head">Services</div>
      <ul aria-label="Services">
        {services.map((s) => {
          const name = s.title || s.id
          // A decided row may be just {id, state}: the service was deleted since.
          const priced = s.charge !== undefined
          return (
            <li key={s.id} data-testid={`pp-service-${s.id}`}>
              {s.state === 'conflict' ? (
                <>
                  <span>{name}</span>
                  <div className="pp-was">{s.note ?? CONFLICT_NOTE}</div>
                  <div>{`proposed: ${servicePrice(s)}`}</div>
                  {s.existing && <div>{`existing: ${servicePrice(s.existing)}`}</div>}
                </>
              ) : (
                <>
                  {s.provider_kind === 'runpod' ? (
                    <>
                      <span>{name}</span>
                      <div>{runpodLine(s)}</div>
                    </>
                  ) : s.local ? (
                    <span>{`${name} (${s.where ? `local, ${s.where}` : 'local'})`}</span>
                  ) : (
                    <span>{priced ? `${name}, ${servicePrice(s)}${providerSuffix(s)}` : name}</span>
                  )}
                  {s.state === 'new' && <span className="pill pill-waiting">new service</span>}
                  {s.sites !== undefined && <div>{`sites: ${list(s.sites)}`}</div>}
                </>
              )}
            </li>
          )
        })}
      </ul>
    </div>
  )
}

const limit = (v: number | null | undefined) => (v == null ? 'none' : dollars(v))

/** The workflow's limits now: what a pending limits proposal changes (null while loading or if unknown). */
function useLimitsBefore(proposal: Proposal | null) {
  const slug = proposal?.kind === 'limits' && proposal.status === 'pending' ? proposal.workflow_slug : null
  const [now, setNow] = useState<{
    budget_usd: number | null
    ceiling_usd: number | null
  } | null>(null)
  useEffect(() => {
    if (!slug) return
    let live = true
    api
      .workflowLimits(slug)
      .then((v) => live && setNow(v))
      .catch(() => {})
    return () => {
      live = false
    }
  }, [slug])
  return now
}

function LimitsFacts({ proposal, now }: { proposal: Proposal; now: { budget_usd: number | null; ceiling_usd: number | null } | null }) {
  const { budget_usd, ceiling_usd, reason } = proposal.body
  const row = (before: number | null | undefined) => (now ? `${limit(before)} → ` : '')
  return (
    <dl className="pp-facts">
      <dt>Workflow</dt>
      <dd>{proposal.workflow_slug}</dd>
      <dt>Wants to</dt>
      <dd>{what(proposal)}</dd>
      <dt>Budget</dt>
      <dd>{`${row(now?.budget_usd)}${limit(budget_usd)}`}</dd>
      <dt>Ceiling</dt>
      <dd>{`${row(now?.ceiling_usd)}${limit(ceiling_usd)}`}</dd>
      <dt>Reason</dt>
      <dd>{reason}</dd>
    </dl>
  )
}

function FamilyList({ label, families, was = {} }: { label: string; families: [string, string][]; was?: Record<string, string> }) {
  if (families.length === 0) return null
  return (
    <dl className="pp-facts" aria-label={label}>
      {families.map(([family, description]) => (
        <Fragment key={family}>
          <dt>{family}</dt>
          <dd>{family in was ? `"${description}" (was "${was[family]}")` : description}</dd>
        </Fragment>
      ))}
    </dl>
  )
}

function RegistryFacts({ proposal }: { proposal: Proposal }) {
  const { assign = {}, families = {}, families_was = {}, reason } = proposal.body
  const was = (proposal.body.was ?? {}) as Record<string, { family: string; variant: string }>
  const listed = Object.entries(families)
  return (
    <>
      <dl className="pp-facts">
        <dt>Workflow</dt>
        <dd>{proposal.workflow_slug}</dd>
        <dt>Wants to</dt>
        <dd>{what(proposal)}</dd>
        <dt>Reason</dt>
        <dd>{reason}</dd>
      </dl>
      <ul aria-label="Assignments">
        {Object.entries(assign).map(([name, a]) => (
          <li key={name}>
            {`${name} → ${a.family}[${a.variant}]${name in was ? ` (was ${was[name].family}[${was[name].variant}])` : ''}`}
          </li>
        ))}
      </ul>
      <FamilyList label="New families" families={listed.filter(([f]) => !(f in families_was))} />
      <FamilyList label="Changed families" families={listed.filter(([f]) => f in families_was)} was={families_was} />
    </>
  )
}

function SitesFacts({ proposal }: { proposal: Proposal }) {
  const { service, sites = [], reason } = proposal.body
  const was = Array.isArray(proposal.body.was) ? proposal.body.was : []
  const lines = (label: string, items: string[]) => (
    <ul aria-label={label} className="pp-sites">
      {(items.length ? items : ['none']).map((x) => (
        <li key={x}>{x}</li>
      ))}
    </ul>
  )
  return (
    <>
      <div className="pp-title">{`Sites of ${service}`}</div>
      <dl className="pp-facts">
        <dt>Workflow</dt>
        <dd>{proposal.workflow_slug}</dd>
        <dt>New sites</dt>
        <dd>{lines('New sites', sites)}</dd>
        <dt>Old sites</dt>
        <dd>{lines('Old sites', was)}</dd>
        <dt>Reason</dt>
        <dd>{reason}</dd>
      </dl>
    </>
  )
}

/** A group proposal: the nodes that go into one plain box. Nothing inside changes, so there is no code or test. */
function GroupFacts({ proposal }: { proposal: Proposal }) {
  const { nodes = [], title, why } = proposal.body
  return (
    <>
      <div className="pp-title">{`Group into ${title}`}</div>
      <dl className="pp-facts">
        <dt>Workflow</dt>
        <dd>{proposal.workflow_slug}</dd>
        <dt>Nodes</dt>
        <dd>
          <ul aria-label="Nodes" className="pp-sites">
            {nodes.map((x) => (
              <li key={x}>{x}</li>
            ))}
          </ul>
        </dd>
        <dt>Inside</dt>
        <dd>Nothing inside changes: every node runs as before.</dd>
        <dt>Why</dt>
        <dd>{why}</dd>
      </dl>
    </>
  )
}

const boxAgentOf = (v: unknown): BoxAgent | null =>
  v && typeof v === 'object' && !Array.isArray(v) && typeof (v as BoxAgent).profile === 'string' ? (v as BoxAgent) : null

/** A box agent proposal: the box, the profile its agent gets (or none), the instructions and what it replaces. */
function BoxAgentFacts({ proposal }: { proposal: Proposal }) {
  const { node, profile = null, instructions = '', why } = proposal.body
  const known = 'was' in proposal.body // absent: what the box had is not known
  const was = boxAgentOf(proposal.body.was)
  return (
    <>
      <div className="pp-title">{what(proposal)}</div>
      <dl className="pp-facts">
        <dt>Workflow</dt>
        <dd>{proposal.workflow_slug}</dd>
        <dt>Box</dt>
        <dd>{node}</dd>
        <dt>Profile</dt>
        <dd>
          {profile ?? 'no agent'}
          <Was now={profile ?? 'no agent'} before={!known ? undefined : was ? was.profile : 'no agent'} />
        </dd>
        <dt>Instructions</dt>
        <dd>{profile ? <pre className="insp-ro-value">{instructions || 'none'}</pre> : 'none'}</dd>
        <dt>Why</dt>
        <dd>{why}</dd>
      </dl>
    </>
  )
}

const actionList = (label: string, actions: string[]) => (
  <ul aria-label={label} className="pp-sites">
    {actions.length ? actions.map((a) => <li key={a}>{ACTION_LABELS[a] ?? a}</li>) : <li>read only</li>}
  </ul>
)

/** A profile proposal: the actions it would allow, against those it had, and why. */
function ProfileFacts({ proposal }: { proposal: Proposal }) {
  const { name, actions = [], why } = proposal.body
  const was = Array.isArray(proposal.body.was) ? proposal.body.was : null
  return (
    <>
      <div className="pp-title">{what(proposal)}</div>
      <dl className="pp-facts">
        <dt>Workflow</dt>
        <dd>{proposal.workflow_slug}</dd>
        <dt>Profile</dt>
        <dd>{name}</dd>
        <dt>May</dt>
        <dd>{actionList('May', actions)}</dd>
        <dt>Had</dt>
        <dd>{was ? actionList('Had', was) : 'a new profile'}</dd>
        <dt>Reads</dt>
        <dd>{EVERY_PROFILE_READS}</dd>
        <dt>Why</dt>
        <dd>{why}</dd>
      </dl>
    </>
  )
}

/** A service stop proposal: the service of a live run and how long after approval it stops. */
function ServiceStopFacts({ proposal }: { proposal: Proposal }) {
  const { node_id, run_id, minutes, why } = proposal.body
  return (
    <>
      <div className="pp-title">{what(proposal)}</div>
      <dl className="pp-facts">
        <dt>Workflow</dt>
        <dd>{proposal.workflow_slug}</dd>
        <dt>Service</dt>
        <dd>{node_id}</dd>
        <dt>Run</dt>
        <dd>{run_id ? `#${shortId(run_id)}` : '–'}</dd>
        <dt>Stops</dt>
        <dd>{minutes == null ? 'not given' : `${minutes} min after you approve`}</dd>
        <dt>Why</dt>
        <dd>{why}</dd>
      </dl>
    </>
  )
}

/** The test a node proposal passed, or why there is none to show. */
/** A master proposal: the versions its approval publishes, every change it makes inside the box, what moves in
 * the workflow, its services and test. */
function MasterFacts({ proposal }: { proposal: Proposal }) {
  const why = proposal.body.case
  return (
    <>
      <dl className="pp-facts">
        <dt>Workflow</dt>
        <dd>{proposal.workflow_slug}</dd>
        <dt>Wants to</dt>
        <dd>{what(proposal)}</dd>
        {proposal.registry_name && (
          <>
            <dt>Registry</dt>
            <dd>{proposal.registry_name}</dd>
          </>
        )}
        <dt>Publishes</dt>
        <dd>
          <ul className="pp-versions" aria-label="Versions it publishes">
            {(proposal.versions ?? []).map((v) => (
              <li key={v.registry_name}>{v.registry_name}</li>
            ))}
          </ul>
        </dd>
        {proposal.changes !== undefined && (
          <>
            <dt>Changes inside</dt>
            {proposal.changes === null || proposal.changes.length === 0 ? (
              <dd aria-label="Changes inside">{proposal.changes === null ? 'a new box' : 'none'}</dd>
            ) : (
              <dd>
                <ul className="pp-versions" aria-label="Changes inside">
                  {proposal.changes.map((c, i) => (
                    <li key={i}>{c}</li>
                  ))}
                </ul>
              </dd>
            )}
          </>
        )}
        {proposal.moves && (
          <>
            <dt>Moves</dt>
            <dd>{proposal.moves}</dd>
          </>
        )}
        <dt>Reach</dt>
        <dd>{why?.reach}</dd>
        <dt>Effect</dt>
        <dd>{why?.effect === 'write' ? 'write' : 'read'}</dd>
      </dl>
      {!!proposal.services?.length && <Services services={proposal.services} />}
      <MasterDrafts proposal={proposal} />
      <div className="pp-why">{why?.why}</div>
      <NodeTest proposal={proposal} />
    </>
  )
}

/** Who decided, where the page says so: only the reviewer is named. */
const byReviewer = (via: string | null) => (via === 'super' ? ' by the reviewer' : '')

function NodeTest({ proposal }: { proposal: Proposal }) {
  const t = proposal.test
  if (t === undefined) return null
  if (t === null) return <div className="insp-muted">No test: proposed before tests were required</div>
  if (t.status === 'missing') return <div className="insp-muted">{`Test #${t.id} is no longer kept`}</div>
  return <TestResults test={t} />
}

function ProposalView({ id, onClose }: { id: number; onClose: () => void }) {
  const refresh = useApprovals((s) => s.refresh)
  const [proposal, setProposal] = useState<Proposal | null>(null)
  const [reason, setReason] = useState('')
  const old = useReplaced(proposal)
  const limitsNow = useLimitsBefore(proposal)
  const catalog = useServices((s) => s.data?.providers)
  const loadServices = useServices((s) => s.load)
  useEffect(() => {
    void loadServices()
  }, [loadServices])
  const [busy, setBusy] = useState<'approve' | 'reject' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notApplied, setNotApplied] = useState<string | null>(null)

  useEffect(() => {
    let live = true
    api
      .proposal(id)
      .then((p) => live && setProposal(p))
      .catch((err: unknown) => live && setError(message(err)))
    return () => {
      live = false
    }
  }, [id])

  if (!proposal) {
    return (
      <>
        {error ? <div className="sf-error">{error}</div> : <div className="insp-muted">loading…</div>}
        <div className="hid-actions">
          <button type="button" className="pp-quiet" onClick={onClose}>
            Back
          </button>
        </div>
      </>
    )
  }

  if (isDeployKind(proposal.kind)) return <DeployApproval proposal={proposal} onClose={onClose} />
  const isLimits = proposal.kind === 'limits'
  const { spec } = proposal.body
  const why = proposal.body.case ?? {
    why: '',
    reach: '',
    effect: 'read' as const,
  }
  const providers: Record<string, ProviderFields> = {
    ...Object.fromEntries((catalog ?? []).map((p) => [p.id, p])),
    ...proposal.body.new_providers,
  }
  const was = old && old !== 'failed' ? old : undefined
  const effect = why.effect === 'write' ? 'write' : 'read'
  const declared = list(spec?.secrets ?? [])
  const secrets = list([...(spec?.secrets ?? []), ...serviceKeys(proposal.services, providers)]) // every key the node gets
  const packages = list(spec?.packages ?? [])
  const settled = proposal.status !== 'pending' && proposal.status !== 'failed'
  const decide = async (approve: boolean) => {
    setBusy(approve ? 'approve' : 'reject')
    setError(null)
    setNotApplied(null)
    try {
      // A master is approved with the numbers on screen: if they changed meanwhile, nothing is published.
      const shown = proposal.kind === 'master' ? proposal.body.versions : undefined
      const after = approve
        ? await (shown ? api.approveProposal(id, shown) : api.approveProposal(id))
        : await api.rejectProposal(id, reason)
      if (after.not_applied) {
        // Nothing changed and it is still pending: show why, with the numbers it would publish now.
        setNotApplied(after.not_applied)
        setProposal(await api.proposal(id).catch(() => after))
        await refresh()
        return
      }
      if (after.status === 'approved') void useWorkflow.getState().followApprovals() // even if the list missed it
      await refresh()
      if (after.status === 'failed')
        setProposal(after) // the installer error stays on screen, Approve again
      else onClose()
    } catch (err) {
      setError(message(err))
      await refresh()
      // Decided elsewhere (409): show how it settled instead of buttons that no longer work.
      if (err instanceof ApiError && err.status === 409) {
        await api.proposal(id).then(setProposal, () => {})
      }
    } finally {
      setBusy(null)
    }
  }

  return (
    <>
      {isLimits ? (
        <LimitsFacts proposal={proposal} now={limitsNow} />
      ) : proposal.kind === 'master' ? (
        <MasterFacts proposal={proposal} />
      ) : proposal.kind === 'registry' ? (
        <RegistryFacts proposal={proposal} />
      ) : proposal.kind === 'sites' ? (
        <SitesFacts proposal={proposal} />
      ) : proposal.kind === 'group' ? (
        <GroupFacts proposal={proposal} />
      ) : proposal.kind === 'box_agent' ? (
        <BoxAgentFacts proposal={proposal} />
      ) : proposal.kind === 'profile' ? (
        <ProfileFacts proposal={proposal} />
      ) : proposal.kind === 'service_stop' ? (
        <ServiceStopFacts proposal={proposal} />
      ) : (
        <div className="modal-split">
          <div className="modal-col">
            <dl className="pp-facts">
              <dt>Workflow</dt>
              <dd>{proposal.workflow_slug}</dd>
              <dt>Wants to</dt>
              <dd>{what(proposal)}</dd>
              {proposal.registry_name && (
                <>
                  <dt>Registry</dt>
                  <dd>{proposal.registry_name}</dd>
                </>
              )}
              {proposal.body.family && proposal.body.family_description && (
                <>
                  <dt>New family</dt>
                  <dd>{`${proposal.body.family}: ${proposal.body.family_description}`}</dd>
                </>
              )}
              <dt>Reach</dt>
              <dd>{why.reach}</dd>
              <dt>Effect</dt>
              <dd>
                {effect}
                <Was now={effect} before={was?.effect} />
              </dd>
              <dt>Secrets</dt>
              <dd>
                {secrets}
                <Was now={declared} before={was && list(was.secrets)} />
              </dd>
              <dt>Packages</dt>
              <dd>
                {packages}
                <Was now={packages} before={was && list(was.packages)} />
              </dd>
            </dl>
            <NetworkLines lines={spec ? networkLines(spec.network, spec.lan, spec.host_ports) : networkLinesOfTexts(proposal.code)} />
            {!!proposal.services?.length && <Services services={proposal.services} />}
            <div className="pp-why">{why.why}</div>
            {proposal.kind === 'node' && <NodeTest proposal={proposal} />}
          </div>
          <div className="pp-code">
            <Code proposal={proposal} old={old} />
          </div>
        </div>
      )}
      {proposal.status === 'failed' && (
        <div className="sf-error" role="alert">
          Install failed: {proposal.error}
        </div>
      )}
      {notApplied && (
        <div className="sf-error" role="alert">
          Not applied: {notApplied}
        </div>
      )}
      {error && <div className="sf-error">{error}</div>}
      {settled ? (
        <>
          <div className="insp-muted">{`This proposal is already ${proposal.status}${byReviewer(proposal.via)}.`}</div>
          <div className="hid-actions">
            <button type="button" className="pp-quiet" onClick={onClose}>
              Back
            </button>
          </div>
        </>
      ) : (
        <>
          <input
            className="sf-input"
            aria-label="Reason"
            placeholder="Reason (for a rejection)"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
          <div className="hid-actions">
            <button type="button" className="pp-quiet" disabled={busy !== null} onClick={onClose}>
              Back
            </button>
            <button type="button" className="pp-reject" disabled={busy !== null} onClick={() => decide(false)}>
              {busy === 'reject' ? 'Rejecting…' : 'Reject'}
            </button>
            <button type="button" disabled={busy !== null} onClick={() => decide(true)}>
              {busy === 'approve' ? 'Approving…' : 'Approve'}
            </button>
          </div>
        </>
      )}
    </>
  )
}

/** The node a waiting test is about: its spec, or the library version it names. */
function useTestSpec(test: TestRecord): LibrarySpec | null | 'failed' {
  const { spec, library } = test.body.target
  const [loaded, setLoaded] = useState<LibrarySpec | 'failed' | null>(null)
  useEffect(() => {
    if (spec || !library) return
    let live = true
    api
      .libraryVersion(library.name, library.version)
      .then((v) => live && setLoaded(v.spec))
      .catch(() => live && setLoaded('failed'))
    return () => {
      live = false
    }
  }, [spec, library?.name, library?.version]) // eslint-disable-line react-hooks/exhaustive-deps
  return spec ?? loaded
}

/** The catalog's entry for each service the node declares, as a proposal would show it. */
function catalogServices(ids: string[], data: ServicesResponse | null): ProposalService[] {
  return ids.map((id) => {
    const local = data?.local_services?.find((x) => x.id === id)
    if (local) return { id, title: local.title, state: 'existing', local: true, where: local.where }
    const s = data?.services.find((x) => x.id === id)
    if (!s) return { id, state: 'existing' }
    const provider = data?.providers.find((p) => p.id === s.provider)
    return {
      ...s,
      state: 'existing',
      provider_kind: provider?.kind ?? null,
      provider_title: provider?.title ?? null,
      provider_state: provider ? 'existing' : null,
      sites: s.sites ?? [],
    }
  })
}

function WaitingTest({ test, onDecided }: { test: TestRecord; onDecided: () => Promise<void> }) {
  const spec = useTestSpec(test)
  const data = useServices((s) => s.data)
  const [busy, setBusy] = useState<'approve' | 'reject' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const node = spec && spec !== 'failed' ? spec : null
  const services = catalogServices(node?.services ?? [], data)
  const providers = Object.fromEntries((data?.providers ?? []).map((p) => [p.id, p]))
  const keys = list([...(node?.secrets ?? []), ...serviceKeys(services, providers)])
  const title = node?.title ?? test.body.target.library?.name ?? `test #${test.id}`
  const isDraft = !!test.body.target.spec
  // What a draft asks of this machine: approving the test grants it, on an approved node's network.
  const asks = isDraft && node?.network
    ? [...(node.lan ? ['Home network'] : []), ...(node.host_ports?.length ? [`This machine's ports: ${node.host_ports.join(', ')}`] : [])]
    : []
  // A draft's network is otherwise only its services' sites, through the proxy; a library node's is as approved.
  const sites = !node
    ? 'unknown'
    : !node.network
      ? 'none: no network'
      : asks.length
        ? "not limited: it asks for the home network or this machine's ports"
        : isDraft
          ? list([...new Set(services.flatMap((s) => s.sites ?? []))])
          : 'not limited: the approved network'
  const network = node ? (isDraft ? networkLines(node.network) : networkLines(node.network, node.lan, node.host_ports)) : []
  const decide = async (approve: boolean) => {
    setBusy(approve ? 'approve' : 'reject')
    setError(null)
    try {
      await (approve ? api.approveTest(test.id) : api.rejectTest(test.id))
    } catch (err) {
      setError(message(err)) // a 409: decided elsewhere; the list refresh drops it
    } finally {
      setBusy(null)
    }
    await onDecided()
  }
  return (
    <div className="pp-waiting-test" data-testid={`pp-test-${test.id}`}>
      <div>{`Test #${test.id} of ${test.workflow_slug}: run node ${title} on its own`}</div>
      {spec === 'failed' && <div className="sf-error">The node could not be loaded; its keys and services are unknown.</div>}
      <div className="pp-network">{UNREVIEWED}</div>
      <NetworkLines lines={asks} />
      <NetworkLines lines={test.overlaps ?? []} />
      <NetworkLines
        lines={(test.storage_reads ?? []).map((r) =>
          r.problem
            ? `Reads your files: ${r.port} ← ${r.title}, read-only — can no longer be given: ${r.problem}`
            : `Reads your files: ${r.port} ← ${r.title} (${r.kind === 'managed' ? 'managed folder' : r.kind === 'server' ? 'a server folder' : 'a folder you chose'}), read-only`,
        )}
      />
      <dl className="pp-facts">
        <dt>Keys</dt>
        <dd>{keys}</dd>
        <dt>Packages</dt>
        <dd>{node ? list(node.packages ?? []) : 'unknown'}</dd>
        <dt>Sites</dt>
        <dd data-testid="pp-test-sites">{sites}</dd>
      </dl>
      <NetworkLines lines={network} />
      {services.length > 0 && <Services services={services} />}
      {node && (
        <details className="pp-code">
          <summary>Code</summary>
          <ReadOnlyCode text={node.code} />
        </details>
      )}
      {error && <div className="sf-error">{error}</div>}
      <div className="hid-actions">
        <button type="button" className="pp-reject" disabled={busy !== null} onClick={() => decide(false)}>
          {busy === 'reject' ? 'Rejecting…' : 'Reject'}
        </button>
        <button type="button" disabled={busy !== null} onClick={() => decide(true)}>
          {busy === 'approve' ? 'Approving…' : 'Approve'}
        </button>
      </div>
    </div>
  )
}

function ProposalsPanel({ onClose }: { onClose: () => void }) {
  const proposals = useApprovals((s) => s.proposals)
  const error = useApprovals((s) => s.error)
  const [selected, setSelected] = useState<number | null>(null)
  const waiting = useApprovals((s) => s.waitingTests)
  const refresh = useApprovals((s) => s.refresh)
  const loadServices = useServices((s) => s.load)
  useEffect(() => {
    void loadServices()
  }, [loadServices])
  return (
    <div className="hid-overlay">
      <div className="hid-dialog modal-wide pp-dialog" role="dialog" aria-modal="true" aria-label="Proposals">
        <div className="hid-head">{selected === null ? 'Proposals' : `Proposal #${selected}`}</div>
        {selected !== null ? (
          <ProposalView key={selected} id={selected} onClose={() => setSelected(null)} />
        ) : (
          <>
            {error && <div className="sf-error">Failed to load proposals: {error}</div>}
            {!proposals.length && !waiting.length && <div className="insp-muted">Nothing is waiting for you.</div>}
            {waiting.length > 0 && (
              <section className="pp-waiting-tests" aria-label="Tests waiting for you">
                <div className="pp-services-head">Tests waiting for you</div>
                {waiting.map((t) => (
                  <WaitingTest key={t.id} test={t} onDecided={refresh} />
                ))}
              </section>
            )}
            <div className="pp-list">
              {proposals.map((p) => (
                <button key={p.id} type="button" className="pp-item" onClick={() => setSelected(p.id)}>
                  <span className={`pill pill-${p.status === 'failed' ? 'failed' : 'waiting'}`}>{p.status}</span>
                  {p.via === 'super' && <span className="pp-item-by">by the reviewer</span>}
                  <span className="pp-item-what">{what(p)}</span>
                  <span className="pp-item-wf">{p.workflow_slug}</span>
                </button>
              ))}
            </div>
            <div className="hid-actions">
              <button type="button" className="pp-quiet" onClick={onClose}>
                Close
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  )
}

/** Top bar button counting the proposals that wait for the owner (polled); opens the panel. */
export default function ProposalsBadge() {
  const count = useApprovals((s) => s.proposals.length + s.waitingTests.length)
  const refresh = useApprovals((s) => s.refresh)
  const [open, setOpen] = useState(false)

  useEffect(() => {
    void refresh()
    const every = setInterval(() => void refresh(), POLL_MS)
    return () => clearInterval(every)
  }, [refresh])

  return (
    <>
      <button type="button" onClick={() => setOpen(true)} aria-haspopup="dialog">
        Proposals {count}
      </button>
      {open && <ProposalsPanel onClose={() => setOpen(false)} />}
    </>
  )
}
