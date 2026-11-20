import { useState } from 'react'
import { useRun, type PendingInput } from '../store/run'
import { findNode, useWorkflow } from '../store/workflow'
import { usePhoneDisplays } from './phone/phoneDisplays'

function InputForm({ pending }: { pending: PendingInput }) {
  const provideInput = useRun((s) => s.provideInput)
  const kind = pending.schema.type === 'boolean' ? 'boolean' : pending.schema.type === 'object' ? 'object' : 'string'
  const [text, setText] = useState(kind === 'object' ? '{}' : '')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  let parseError: string | null = null
  let parsed: unknown = undefined
  if (kind === 'object') {
    try {
      parsed = JSON.parse(text)
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) parseError = 'must be a JSON object'
    } catch (err) {
      parseError = err instanceof Error ? err.message : 'invalid JSON'
    }
  }

  const submit = async (value: unknown) => {
    setBusy(true)
    setError(null)
    try {
      await provideInput(pending.nodeId, value)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      setBusy(false)
    }
  }

  return (
    <>
      {kind === 'boolean' ? (
        <div className="hid-actions">
          <button type="button" disabled={busy} onClick={() => submit(true)}>Yes</button>
          <button type="button" disabled={busy} onClick={() => submit(false)}>No</button>
        </div>
      ) : (
        <>
          <textarea
            className={kind === 'object' ? 'sf-input sf-json hid-input' : 'sf-input hid-input'}
            aria-label="Your input"
            autoFocus
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
          {parseError && <div className="sf-error">{parseError}</div>}
          <div className="hid-actions">
            <button
              type="button"
              disabled={busy || !!parseError}
              onClick={() => submit(kind === 'object' ? parsed : text)}
            >
              Submit
            </button>
          </div>
        </>
      )}
      {error && <div className="sf-error">{error}</div>}
    </>
  )
}

export default function HumanInputDialog() {
  const workflow = useWorkflow((s) => s.workflow)
  const openBoxes = useWorkflow((s) => s.openBoxes)
  // A Display's buttons are answered in its window, never in free text; the dialog takes the oldest other wait.
  const pending = useRun((s) =>
    s.pendingInputs.find((w) => !(Array.isArray(w.schema.enum) && ['display', 'picker'].includes(findNode(workflow, openBoxes, w.nodeId)?.type ?? ''))),
  )
  const title = useWorkflow((s) => {
    const node = pending ? findNode(s.workflow, s.openBoxes, pending.nodeId) : undefined
    return node?.title || pending?.nodeId || ''
  })
  usePhoneDisplays() // a Display waiting for a button opens its own window
  if (!pending) return null
  return (
    <div className="hid-overlay">
      <div className="hid-dialog" role="dialog" aria-modal="true" aria-label="Human input">
        <div className="hid-head">Input needed · {title}</div>
        <div className="hid-prompt">{pending.prompt}</div>
        <InputForm key={`${pending.nodeId}:${pending.iteration}`} pending={pending} />
      </div>
    </div>
  )
}
