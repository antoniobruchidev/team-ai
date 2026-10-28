import { useState } from 'react'
import { useRun, type PendingInput } from '../store/run'
import { useWindows } from '../store/windows'
import { useWorkflow } from '../store/workflow'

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
      await provideInput(value)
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
  const pending = useRun((s) => s.pendingInput)
  const title = useWorkflow((s) => {
    const node = s.workflow?.nodes.find((n) => n.id === pending?.nodeId)
    return node?.title || pending?.nodeId || ''
  })
  const inWindow = useWindows((s) => !!pending && Array.isArray(pending.schema.enum) && s.displays.includes(pending.nodeId))
  if (!pending || inWindow) return null // a Display's buttons are answered in its open window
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
