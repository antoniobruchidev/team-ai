import { useEffect, useState } from 'react'
import { api, apiMessage } from '../api/client'
import type { GitHubStatus, TicketAuth } from '../types'

export function GitHubPanel({ onClose }: { onClose: () => void }) {
  const [status, setStatus] = useState<GitHubStatus | null>(null)
  const [token, setToken] = useState('')
  const [auth, setAuth] = useState<TicketAuth>('subscription')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const load = async () => {
    const next = await api.github()
    setStatus(next)
    setAuth(next.default_auth)
  }

  useEffect(() => {
    api.github().then(
      (next) => (setStatus(next), setAuth(next.default_auth)),
      (err: unknown) => setError(apiMessage(err)),
    )
  }, [])

  const save = async () => {
    const value = token
    setToken('')
    setBusy(true)
    setError(null)
    try {
      const next = await api.configureGitHub(value || undefined, auth)
      setStatus(next)
      setAuth(next.default_auth)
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
      await api.forgetGitHub()
      await load()
    } catch (err) {
      setError(apiMessage(err))
    } finally {
      setBusy(false)
    }
  }

  const shownError = error ?? status?.error ?? null

  return (
    <div className="settings-panel">
      {status?.configured ? <div>Repository {status.repo}. A token is set.</div> : status && <div>No token is set.</div>}
      <label className="tg-field">
        Token
        <input
          type="password"
          className="sf-input"
          autoComplete="off"
          autoFocus
          value={token}
          onChange={(e) => setToken(e.target.value)}
        />
      </label>
      <fieldset className="tg-field">
        <legend>Send to Claude with</legend>
        <label>
          <input type="radio" name="gh-auth" checked={auth === 'subscription'} onChange={() => setAuth('subscription')} />
          Subscription
        </label>
        <label>
          <input type="radio" name="gh-auth" checked={auth === 'api'} onChange={() => setAuth('api')} />
          API key
        </label>
      </fieldset>
      <div className="hid-actions">
        {status?.configured && (
          <button type="button" className="pp-quiet" disabled={busy} onClick={() => void forget()}>
            Forget
          </button>
        )}
        <button
          type="button"
          disabled={busy || !status || (!status.configured && !token)}
          onClick={() => void save()}
        >
          Save
        </button>
      </div>
      {shownError && <div className="sf-error">{shownError}</div>}
      <div className="hid-actions">
        <button type="button" className="pp-quiet" onClick={onClose}>
          Close
        </button>
      </div>
    </div>
  )
}

/** The panel in its own overlay, for a ticket that finds GitHub unset. */
export default function GitHubDialog({ onClose }: { onClose: () => void }) {
  return (
    <div className="hid-overlay">
      <div className="hid-dialog" role="dialog" aria-modal="true" aria-label="GitHub">
        <div className="hid-head">GitHub</div>
        <GitHubPanel onClose={onClose} />
      </div>
    </div>
  )
}
