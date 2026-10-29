import { useEffect, useState } from 'react'
import { api, apiMessage } from '../api/client'
import type { CodespacesConfig } from '../types'
import { EXPOSED } from './GitHubDialog'

/** The tokens a Codespace job runs under; both are write-only. */
export default function CodespacesDialog({ onClose }: { onClose: () => void }) {
  const [config, setConfig] = useState<CodespacesConfig | null>(null)
  const [exposed, setExposed] = useState(false)
  const [claudeToken, setClaudeToken] = useState('')
  const [githubToken, setGithubToken] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    api.codespacesConfig().then(setConfig, (err: unknown) => setError(apiMessage(err)))
    api.github().then(
      (g) => setExposed(g.exposed),
      () => undefined,
    )
  }, [])

  const save = async () => {
    const body: { claude_token?: string; github_token?: string } = {}
    if (claudeToken) body.claude_token = claudeToken
    if (githubToken) body.github_token = githubToken
    setClaudeToken('')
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

  const forget = async (which: 'claude_token' | 'github_token') => {
    setBusy(true)
    setError(null)
    try {
      await api.forgetCodespacesToken(which)
      setConfig(await api.codespacesConfig())
    } catch (err) {
      setError(apiMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="hid-overlay">
      <div className="hid-dialog" role="dialog" aria-modal="true" aria-label="Codespaces">
        <div className="hid-head">Codespaces</div>
        {config && (
          <>
            <div>
              Claude token: {config.claude_token ? 'set' : 'not set'}
              {config.claude_token && (
                <button type="button" disabled={busy} onClick={() => void forget('claude_token')} aria-label="Forget Claude token">
                  Forget
                </button>
              )}
            </div>
            <div>
              Codespaces token: {config.separate_github_token ? 'set' : 'not set (the GitHub token is used)'}
              {config.separate_github_token && (
                <button type="button" disabled={busy} onClick={() => void forget('github_token')} aria-label="Forget Codespaces token">
                  Forget
                </button>
              )}
            </div>
          </>
        )}
        {exposed ? (
          <div className="sf-error">{EXPOSED}</div>
        ) : (
          <>
            <div>Make the Claude token with claude setup-token, just for this route, so you can revoke it alone.</div>
            <label className="tg-field">
              Claude token
              <input type="password" className="sf-input" autoComplete="off" value={claudeToken} onChange={(e) => setClaudeToken(e.target.value)} />
            </label>
            <label className="tg-field">
              Codespaces token (optional)
              <input type="password" className="sf-input" autoComplete="off" value={githubToken} onChange={(e) => setGithubToken(e.target.value)} />
            </label>
          </>
        )}
        <div className="hid-actions">
          {!exposed && (
            <button type="button" disabled={busy || (!claudeToken && !githubToken)} onClick={() => void save()}>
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
