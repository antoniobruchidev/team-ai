import { useCallback, useEffect, useState } from 'react'
import { ApiError, api } from '../api/client'
import type { TelegramStatus } from '../types'

const POLL_MS = 3000

const errorMessage = (err: unknown): string => {
  if (err instanceof ApiError && err.detail && typeof err.detail === 'object' && 'message' in err.detail) {
    return String((err.detail as { message: unknown }).message)
  }
  return err instanceof Error ? err.message : String(err)
}

export default function TelegramDialog({ onClose }: { onClose: () => void }) {
  const [status, setStatus] = useState<TelegramStatus | null>(null)
  const [token, setToken] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const refresh = useCallback(async () => {
    try {
      setStatus(await api.telegram())
      setError(null)
    } catch (err) {
      setError(errorMessage(err))
    }
  }, [])

  useEffect(() => {
    api.telegram().then(setStatus, (err: unknown) => setError(errorMessage(err)))
  }, [])

  const waiting = !!status && status.configured && !status.paired
  useEffect(() => {
    if (!waiting) return
    const timer = setInterval(() => void refresh(), POLL_MS)
    return () => clearInterval(timer)
  }, [waiting, refresh])

  const save = async () => {
    const value = token
    setToken('')
    setBusy(true)
    setError(null)
    try {
      setStatus(await api.configureTelegram(value))
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  const forget = async () => {
    setBusy(true)
    setError(null)
    try {
      await api.forgetTelegram()
      await refresh()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  const shownError = error ?? status?.error ?? null

  return (
    <div className="hid-overlay">
      <div className="hid-dialog" role="dialog" aria-modal="true" aria-label="Telegram">
        <div className="hid-head">Telegram</div>
        {status && !status.configured && (
          <>
            <label className="tg-field">
              Bot token
              <input
                type="password"
                className="sf-input"
                autoComplete="off"
                autoFocus
                value={token}
                onChange={(e) => setToken(e.target.value)}
              />
            </label>
            <div className="hid-actions">
              <button type="button" disabled={busy || !token} onClick={() => void save()}>
                Save
              </button>
            </div>
          </>
        )}
        {status?.configured && !status.paired && (
          <div>
            {status.pairing_code
              ? `Send /pair ${status.pairing_code} to ${status.bot} in Telegram.`
              : 'Pairing closed after too many wrong codes. Forget and save the token again to get a new code.'}
          </div>
        )}
        {status?.paired && <div>Paired with {status.chat}.</div>}
        {status?.configured && (
          <div className="hid-actions">
            <button type="button" disabled={busy} onClick={() => void forget()}>
              Forget
            </button>
          </div>
        )}
        {shownError && <div className="sf-error">{shownError}</div>}
        <div className="hid-actions">
          <button type="button" onClick={onClose}>
            Close
          </button>
        </div>
      </div>
    </div>
  )
}
