import { useEffect, useState } from 'react'
import { api, apiMessage } from '../api/client'

/** Once, for who had a Claude token saved by TeamAI 0.4.0 or older: it was deleted at the first start. */
export default function TokenNotice() {
  const [due, setDue] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api.tokenNotice().then(
      (n) => setDue(n.due),
      () => undefined,
    )
  }, [])

  const close = async () => {
    setBusy(true)
    setError(null)
    try {
      await api.closeTokenNotice()
      setDue(false)
    } catch (err) {
      setError(apiMessage(err))
    } finally {
      setBusy(false)
    }
  }

  if (!due) return null
  return (
    <div className="limit-banner" role="status">
      <span>
        TeamAI no longer keeps a Claude token. The one saved in Settings &gt; Codespaces was deleted. A backup from an upgrade
        may still hold it. If you use that token nowhere else, for example not as the GitHub secret for builds, also revoke it
        in your Claude account: see “The old Claude token” in the Codespaces guide.
        {error && <span className="limits-error" role="alert"> {error}</span>}
      </span>
      <button type="button" disabled={busy} onClick={() => void close()}>
        OK
      </button>
    </div>
  )
}
