import { useEffect, useState } from 'react'
import { ApiError, api } from '../api/client'
import { useApprovals } from '../store/approvals'
import { useWorkflow } from '../store/workflow'
import type { LibrarySpec, Proposal, ProposalService } from '../types'
import CodeEditor from './CodeEditor'
import { lineDiff } from './lineDiff'
import { NetworkLines, networkLines, networkLinesOfTexts } from './NetworkLines'
import { servicePrice } from './settings/prices'

const POLL_MS = 15_000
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
  const spec = proposal?.body.spec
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

/** `KEY (service id)` per declared service with a key; for a conflict the existing key, the one the node gets. */
function serviceKeys(services: ProposalService[] = []): string[] {
  return services.flatMap((s) => {
    const key = s.state === 'conflict' ? s.existing?.key : s.key
    return key ? [`${key} (service ${s.id})`] : []
  })
}

/** "was: …" next to a fact that differs from the replaced version. */
function Was({ now, before }: { now: string; before: string | undefined }) {
  return before !== undefined && before !== now ? <span className="pp-was"> was: {before}</span> : null
}

function what(p: Proposal): string {
  const { spec, replaces, node_id } = p.body
  if (!spec) return `run new code in node ${node_id}`
  return replaces == null
    ? `add node ${spec.title}`
    : `change ${spec.title} (a new version, replacing v${replaces})`
}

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
                  <span>{priced ? `${name}, ${servicePrice(s)}` : name}</span>
                  {s.state === 'new' && <span className="pill pill-waiting">new service</span>}
                </>
              )}
            </li>
          )
        })}
      </ul>
    </div>
  )
}

function ProposalView({ id, onClose }: { id: number; onClose: () => void }) {
  const refresh = useApprovals((s) => s.refresh)
  const [proposal, setProposal] = useState<Proposal | null>(null)
  const [reason, setReason] = useState('')
  const old = useReplaced(proposal)
  const [busy, setBusy] = useState<'approve' | 'reject' | null>(null)
  const [error, setError] = useState<string | null>(null)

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

  const { case: why, spec } = proposal.body
  const was = old && old !== 'failed' ? old : undefined
  const effect = why.effect === 'write' ? 'write' : 'read'
  const declared = list(spec?.secrets ?? [])
  const secrets = list([...(spec?.secrets ?? []), ...serviceKeys(proposal.services)]) // every key the node gets
  const packages = list(spec?.packages ?? [])
  const settled = proposal.status !== 'pending' && proposal.status !== 'failed'
  const decide = async (approve: boolean) => {
    setBusy(approve ? 'approve' : 'reject')
    setError(null)
    try {
      const after = approve ? await api.approveProposal(id) : await api.rejectProposal(id, reason)
      if (after.status === 'approved') void useWorkflow.getState().followApprovals() // even if the list missed it
      await refresh()
      if (after.status === 'failed') setProposal(after) // the installer error stays on screen, Approve again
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
      <dl className="pp-facts">
        <dt>Workflow</dt>
        <dd>{proposal.workflow_slug}</dd>
        <dt>Wants to</dt>
        <dd>{what(proposal)}</dd>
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
      <div className="pp-code">
        <Code proposal={proposal} old={old} />
      </div>
      {proposal.status === 'failed' && (
        <div className="sf-error" role="alert">
          Install failed: {proposal.error}
        </div>
      )}
      {error && <div className="sf-error">{error}</div>}
      {settled ? (
        <>
          <div className="insp-muted">This proposal is already {proposal.status}.</div>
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

function ProposalsPanel({ onClose }: { onClose: () => void }) {
  const proposals = useApprovals((s) => s.proposals)
  const error = useApprovals((s) => s.error)
  const [selected, setSelected] = useState<number | null>(null)
  return (
    <div className="hid-overlay">
      <div className="hid-dialog pp-dialog" role="dialog" aria-modal="true" aria-label="Proposals">
        <div className="hid-head">{selected === null ? 'Proposals' : `Proposal #${selected}`}</div>
        {selected !== null ? (
          <ProposalView key={selected} id={selected} onClose={() => setSelected(null)} />
        ) : (
          <>
            {error && <div className="sf-error">Failed to load proposals: {error}</div>}
            {!proposals.length && <div className="insp-muted">Nothing is waiting for you.</div>}
            <div className="pp-list">
              {proposals.map((p) => (
                <button key={p.id} type="button" className="pp-item" onClick={() => setSelected(p.id)}>
                  <span className={`pill pill-${p.status === 'failed' ? 'failed' : 'waiting'}`}>{p.status}</span>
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
  const count = useApprovals((s) => s.proposals.length)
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
