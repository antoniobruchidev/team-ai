import { useState } from 'react'
import { api } from '../api/client'

interface BlobRef {
  $blob: string
  preview?: string
  size?: number
}

const isBlob = (v: unknown): v is BlobRef => !!v && typeof v === 'object' && '$blob' in v

const pretty = (v: unknown) => (typeof v === 'string' ? v : JSON.stringify(v, null, 2))

/** One output port value; a blob reference shows its preview and loads the full value on demand. */
function PortValue({ runId, value }: { runId: string; value: unknown }) {
  const [loaded, setLoaded] = useState<{ value: unknown } | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  if (isBlob(value) && !loaded) {
    const load = async () => {
      setBusy(true)
      setError(null)
      try {
        setLoaded(await api.blob(runId, value.$blob))
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err))
      } finally {
        setBusy(false)
      }
    }
    return (
      <div className="out-blob">
        <pre className="out-pre">
          {value.preview ?? ''}… ({Math.max(1, Math.round((value.size ?? 0) / 1024))} KB)
        </pre>
        <button type="button" className="mini-btn" onClick={load} disabled={busy}>
          {busy ? 'loading…' : 'load'}
        </button>
        {error && <span className="out-error">{error}</span>}
      </div>
    )
  }
  return <pre className="out-pre">{pretty(loaded ? loaded.value : value)}</pre>
}

/** A node's outputs for one iteration, port by port. */
export default function OutputView({ runId, outputs }: { runId: string; outputs: Record<string, unknown> }) {
  const ports = Object.entries(outputs)
  if (!ports.length) return <div className="insp-muted">no outputs</div>
  return (
    <div className="out-view">
      {ports.map(([port, value]) => (
        <div key={port} className="out-port">
          <div className="out-port-name">{port}</div>
          <PortValue runId={runId} value={value} />
        </div>
      ))}
    </div>
  )
}
