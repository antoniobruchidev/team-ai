import { useState } from 'react'
import { useApprovals } from '../store/approvals'
import { useRun, type PendingWrite } from '../store/run'
import { useWorkflow } from '../store/workflow'
import OutputView from './OutputView'

function WriteForm({ pending, runId }: { pending: PendingWrite; runId: string }) {
  const decideWrite = useRun((s) => s.decideWrite)
  const hide = useApprovals((s) => s.hideWrite)
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async (approve: boolean) => {
    setBusy(true)
    setError(null)
    try {
      await decideWrite(pending.approvalId, approve, approve ? '' : reason)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      setBusy(false)
    }
  }

  return (
    <>
      <div className="hid-prompt">This node wants to write with exactly these inputs.</div>
      <div className="pp-scroll">
        <OutputView runId={runId} outputs={pending.inputs} />
      </div>
      <input
        className="sf-input"
        aria-label="Reason"
        placeholder="Reason (for a rejection)"
        value={reason}
        onChange={(e) => setReason(e.target.value)}
      />
      {error && <div className="sf-error">{error}</div>}
      <div className="hid-actions">
        <button type="button" className="pp-quiet" disabled={busy} onClick={() => hide(pending.approvalId)}>
          Later
        </button>
        <button type="button" className="pp-reject" disabled={busy} onClick={() => submit(false)}>
          Reject
        </button>
        <button type="button" disabled={busy} onClick={() => submit(true)}>
          {busy ? 'Working…' : 'Approve'}
        </button>
      </div>
    </>
  )
}

export default function WriteApprovalDialog() {
  const writes = useRun((s) => s.pendingWrites)
  const runId = useRun((s) => s.run?.id)
  const hidden = useApprovals((s) => s.hiddenWrites)
  const focused = useApprovals((s) => s.focusedWrite)
  const pending =
    writes.find((w) => w.approvalId === focused) ?? writes.find((w) => !hidden.includes(w.approvalId)) ?? null
  const title = useWorkflow((s) => {
    const node = s.workflow?.nodes.find((n) => n.id === pending?.nodeId)
    return node?.title || pending?.nodeId || ''
  })
  if (!pending || !runId) return null
  return (
    <div className="hid-overlay">
      <div className="hid-dialog" role="dialog" aria-modal="true" aria-label="Write approval">
        <div className="hid-head">Approve write · {title}</div>
        {writes.length > 1 && <div className="insp-muted">{`${writes.indexOf(pending) + 1} of ${writes.length}`}</div>}
        <WriteForm key={pending.approvalId} pending={pending} runId={runId} />
      </div>
    </div>
  )
}
