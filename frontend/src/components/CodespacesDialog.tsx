import { useEffect, useState } from 'react'
import { api, apiMessage } from '../api/client'
import type { CodespacesConfig } from '../types'

/** The optional GitHub token for Codespaces; write-only. */
export function CodespacesPanel({ onClose }: { onClose: () => void }) {
  const [config, setConfig] = useState<CodespacesConfig | null>(null)
  const [githubToken, setGithubToken] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    api.codespacesConfig().then(setConfig, (err: unknown) => setError(apiMessage(err)))
  }, [])

  const save = async () => {
    const body = { github_token: githubToken }
    setGithubToken('')
    setBusy(true)
    setError(null)
    try {
      setConfig(await api.saveCodespacesConfig(body))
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
      await api.forgetCodespacesToken('github_token')
      setConfig(await api.codespacesConfig())
    } catch (err) {
      setError(apiMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="settings-panel">
      {config && (
        <div>
          Codespaces token: {config.separate_github_token ? 'set' : 'not set (the GitHub token is used)'}
          {config.separate_github_token && (
            <button type="button" disabled={busy} onClick={() => void forget()} aria-label="Forget Codespaces token">
              Forget
            </button>
          )}
        </div>
      )}
      <div>For the Codespace node and Preview. Leave it empty to use the token from the GitHub tab.</div>
      <label className="tg-field">
        Codespaces token (optional)
        <input type="password" className="sf-input" autoComplete="off" value={githubToken} onChange={(e) => setGithubToken(e.target.value)} />
      </label>
      <div className="hid-actions">
        <button type="button" disabled={busy || !githubToken} onClick={() => void save()}>
          Save
        </button>
      </div>
      {error && <div className="sf-error">{error}</div>}
      <div className="hid-actions">
        <button type="button" onClick={onClose}>
          Close
        </button>
      </div>
    </div>
  )
}
