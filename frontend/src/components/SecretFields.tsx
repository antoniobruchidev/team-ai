import { useEffect, useState } from 'react'
import { api } from '../api/client'
import { useLibrary } from '../store/library'
import type { SecretsResponse } from '../types'

const message = (err: unknown) => (err instanceof Error ? err.message : String(err))

/** Write-only: the server never returns a value, and the typed one is dropped as soon as it is sent. */
function SecretField({ name, isSet, used, onSaved }: { name: string; isSet: boolean; used: number; onSaved: () => void }) {
  const [editing, setEditing] = useState(false)
  const [value, setValue] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const showInput = !isSet || editing

  const save = async () => {
    setBusy(true)
    setError(null)
    try {
      await api.putSecret(name, value)
      setValue('')
      setEditing(false)
      onSaved()
    } catch (err) {
      setError(message(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="secret-field">
      <div className="secret-name">{`${name} · used by ${used} workflow${used === 1 ? '' : 's'}`}</div>
      {showInput ? (
        <div className="secret-row">
          <input
            className="sf-input"
            type="password"
            autoComplete="off"
            aria-label={name}
            value={value}
            onChange={(e) => setValue(e.target.value)}
          />
          <button type="button" disabled={busy || !value} onClick={save}>
            Save
          </button>
          {editing && (
            <button type="button" disabled={busy} onClick={() => { setEditing(false); setValue('') }}>
              Cancel
            </button>
          )}
        </div>
      ) : (
        <div className="secret-row">
          <span className="pill pill-done">set</span>
          <button type="button" onClick={() => setEditing(true)}>
            Replace
          </button>
        </div>
      )}
      {error && <div className="sf-error">{error}</div>}
    </div>
  )
}

/** One write-only field per secret a library node declares, in the inspector. */
export default function SecretFields({ names }: { names: string[] }) {
  const [status, setStatus] = useState<SecretsResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const rows = useLibrary((s) => s.rows)
  const refreshLibrary = useLibrary((s) => s.refresh)

  const load = () =>
    api.secrets().then(
      (r) => {
        setStatus(r)
        setError(null)
      },
      (err: unknown) => setError(message(err)),
    )
  useEffect(() => {
    void load()
    void refreshLibrary()
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  if (error) return <div className="sf-error">{error}</div>
  if (!status) return <div className="insp-muted">loading…</div>
  const set = new Set(status.secrets.filter((s) => s.set).map((s) => s.name))
  const usedBy = (name: string) =>
    new Set(rows.filter((r) => r.secrets.some((s) => s.name === name)).flatMap((r) => r.used_by)).size
  return (
    <div className="secret-fields">
      <div className="insp-section">Secrets</div>
      {names.map((n) => (
        <SecretField
          key={n}
          name={n}
          isSet={set.has(n)}
          used={usedBy(n)}
          onSaved={() => {
            void load()
            void refreshLibrary()
          }}
        />
      ))}
      {status.exposed && <div className="insp-muted">The operator runs as you, so it could read this from disk</div>}
    </div>
  )
}
