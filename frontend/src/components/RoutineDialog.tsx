import { useEffect, useState } from 'react'
import { api, apiMessage } from '../api/client'
import type { RoutineStatus } from '../types'
import { EXPOSED } from './GitHubDialog'

/** Sets up the claude.ai/code routine that builds approved plans; the token is write-only. */
export default function RoutineDialog({ onClose }: { onClose: () => void }) {
  const [status, setStatus] = useState<RoutineStatus | null>(null)
  const [exposed, setExposed] = useState(false)
  const [routineId, setRoutineId] = useState('')
  const [token, setToken] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    api.routineStatus().then(setStatus, (err: unknown) => setError(apiMessage(err)))
    api.github().then(
      (g) => setExposed(g.exposed),
      () => undefined,
    )
  }, [])

  const save = async () => {
    const value = token
    setToken('')
    setBusy(true)
    setError(null)
    try {
      setStatus(await api.configureRoutine(routineId.trim(), value))
      setRoutineId('')
    } catch (err) {
      setError(apiMessage(err))
    } finally {
      setBusy(false)
    }
  }

  const forget = async () => {
    setBusy(true)
    setError(null)
    try {
      await api.forgetRoutine()
      setStatus(await api.routineStatus())
    } catch (err) {
      setError(apiMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="hid-overlay">
      <div className="hid-dialog" role="dialog" aria-modal="true" aria-label="Routine">
        <div className="hid-head">Routine</div>
        {status?.configured ? <div>Routine {status.routine_id}. A token is set.</div> : status && <div>No routine is set.</div>}
        {exposed ? (
          <div className="sf-error">{EXPOSED}</div>
        ) : (
          <>
            <label className="tg-field">
              Routine id
              <input className="sf-input" autoComplete="off" value={routineId} onChange={(e) => setRoutineId(e.target.value)} />
            </label>
            <label className="tg-field">
              Token
              <input type="password" className="sf-input" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} />
            </label>
          </>
        )}
        <div className="hid-actions">
          {status?.configured && (
            <button type="button" disabled={busy} onClick={() => void forget()}>
              Forget
            </button>
          )}
          {!exposed && (
            <button type="button" disabled={busy || !routineId.trim() || !token} onClick={() => void save()}>
              Save
            </button>
          )}
        </div>
        {error && <div className="sf-error">{error}</div>}
        <div className="hid-actions">
          <button type="button" onClick={onClose}>
            Close
          </button>
        </div>
      </div>
    </div>
  )
}
