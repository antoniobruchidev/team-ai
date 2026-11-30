import { useState } from 'react'
import { useApprovals } from '../store/approvals'
import { useRun, type PendingWrite } from '../store/run'
import { useWorkflow } from '../store/workflow'
import { NetworkLines, networkLinesOfNode } from './NetworkLines'
import OutputView from './OutputView'

const CONFIG_MAX = 600 // as the phone page cuts it

/** The config as JSON, cut with an ellipsis. */
function configText(config: Record<string, unknown>): string {
  const text = JSON.stringify(config, null, 1)
  return text.length > CONFIG_MAX ? `${text.slice(0, CONFIG_MAX - 1)}…` : text
}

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

  const lines = useWorkflow((s) => {
    const node = s.workflow?.nodes.find((n) => n.id === pending.nodeId)
    const info = s.registry.find((t) => t.name === node?.type)
    return networkLinesOfNode(node && { ...node, config: { ...node.config, ...pending.config } }, info).join('\n')
  })
  return (
    <>
      <div className="modal-split">
        <div className="modal-col">
          {pending.quote && (
            <div className="wa-price" role="group" aria-label="Price">
              <div className="wa-price-total">{`Price: $${pending.quote.cost_usd.toFixed(2)} (estimate)`}</div>
              {pending.quote.lines.map((line, i) => (
                <div key={i} className="wa-price-line">
                  {line}
                </div>
              ))}
            </div>
          )}
          <div className="hid-prompt">This node wants to write with exactly these inputs and this config.</div>
          {pending.summary && <div className="wa-summary">{pending.summary}</div>}
          <NetworkLines lines={lines ? lines.split('\n') : []} />
          <div className="wa-config" role="group" aria-label="Config">
            <span className="sf-label">Config</span>
            <pre className="wa-config-text">{configText(pending.config)}</pre>
          </div>
        </div>
        <div className="pp-scroll">
          <OutputView runId={runId} outputs={pending.inputs} />
        </div>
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
      <div className="hid-dialog modal-wide" role="dialog" aria-modal="true" aria-label="Write approval">
        <div className="hid-head">Approve write · {title}</div>
        {writes.length > 1 && <div className="insp-muted">{`${writes.indexOf(pending) + 1} of ${writes.length}`}</div>}
        <WriteForm key={pending.approvalId} pending={pending} runId={runId} />
      </div>
    </div>
  )
}
