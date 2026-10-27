import { useEffect, useState } from 'react'
import { api } from '../api/client'
import { useApprovals } from '../store/approvals'
import type { Proposal } from '../types'
import CodeEditor from './CodeEditor'
import { lineDiff } from './lineDiff'

const POLL_MS = 15_000
const message = (err: unknown) => (err instanceof Error ? err.message : String(err))

function SideBySide({ before, after, from, to }: { before: string; after: string; from: string; to: string }) {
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

function ReadOnlyCode({ text }: { text: string }) {
  return <CodeEditor value={text} language="python" onChange={() => {}} readOnly height={Math.min(320, 20 + lineCount(text) * 18)} />
}

/** The code of a proposal: texts for a code proposal; a node's source, or its diff against the replaced version. */
function Code({ proposal }: { proposal: Proposal }) {
  const spec = proposal.body.spec
  const replaces = proposal.body.replaces
  const [old, setOld] = useState<{ code: string } | 'failed' | null>(null)

  useEffect(() => {
    if (!spec || replaces == null) return
    let live = true
    api
      .libraryVersion(spec.name, replaces)
      .then((v) => live && setOld({ code: v.spec.code }))
      .catch(() => live && setOld('failed'))
    return () => {
      live = false
    }
  }, [spec, replaces])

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

function what(p: Proposal): string {
  const { spec, replaces, node_id } = p.body
  if (!spec) return `run new code in node ${node_id}`
  return replaces == null
    ? `add node ${spec.title}`
    : `change ${spec.title} (a new version, replacing v${replaces})`
}

function ProposalView({ id, onClose }: { id: number; onClose: () => void }) {
  const refresh = useApprovals((s) => s.refresh)
  const [proposal, setProposal] = useState<Proposal | null>(null)
  const [reason, setReason] = useState('')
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
  const secrets = spec?.secrets ?? []
  const packages = spec?.packages ?? []
  const decide = async (approve: boolean) => {
    setBusy(approve ? 'approve' : 'reject')
    setError(null)
    try {
      const after = approve ? await api.approveProposal(id) : await api.rejectProposal(id, reason)
      await refresh()
      if (after.status === 'failed') setProposal(after) // the installer error stays on screen, Approve again
      else onClose()
    } catch (err) {
      setError(message(err))
      await refresh()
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
        <dd>{why.effect === 'write' ? 'write' : 'read'}</dd>
        <dt>Secrets</dt>
        <dd>{secrets.join(', ') || 'none'}</dd>
        <dt>Packages</dt>
        <dd>{packages.join(', ') || 'none'}</dd>
      </dl>
      <div className="pp-why">{why.why}</div>
      <div className="pp-code">
        <Code proposal={proposal} />
      </div>
      {proposal.status === 'failed' && (
        <div className="sf-error" role="alert">
          Install failed: {proposal.error}
        </div>
      )}
      <input
        className="sf-input"
        aria-label="Reason"
        placeholder="Reason (for a rejection)"
        value={reason}
        onChange={(e) => setReason(e.target.value)}
      />
      {error && <div className="sf-error">{error}</div>}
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
