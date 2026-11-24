import qrcode from 'qrcode-generator'
import { useMemo, useState } from 'react'
import { devicesApi, isShellLocked } from '../../api/client'
import ShellUnlock, { shellMessage } from '../shell/ShellUnlock'

function Qr({ text }: { text: string }) {
  const svg = useMemo(() => {
    const q = qrcode(0, 'M')
    q.addData(text)
    q.make()
    return q.createSvgTag({ cellSize: 4, margin: 2, scalable: true })
  }, [text])
  // the markup comes from the QR library over a link the backend built; it holds no user HTML
  return <div className="connect-qr" role="img" aria-label="QR code of the pairing link" dangerouslySetInnerHTML={{ __html: svg }} />
}

/** Connect phone: mints a one-use pair link and shows it as a QR code. */
export function ConnectPhone() {
  const [link, setLink] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [needUnlock, setNeedUnlock] = useState(false)

  const connect = async () => {
    setBusy(true)
    setErr(null)
    try {
      // behind a proxy the server knows its own address; otherwise this page's own address is the base
      setLink((await devicesApi.pairCode(window.location.origin)).url)
    } catch (e) {
      setLink(null)
      // the shell is on and this device is locked: the password, then the same request again
      if (isShellLocked(e)) setNeedUnlock(true)
      else setErr(shellMessage(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="settings-prov" aria-label="Connect phone">
      <div className="settings-prov-h">
        <button type="button" className="settings-ghost" disabled={busy} onClick={() => void connect()}>
          Connect phone
        </button>
      </div>
      {link && (
        <div className="settings-prov-b">
          <Qr text={link} />
          <div className="settings-hint"><code>{link}</code></div>
          <div className="settings-hint">Works once, for 10 minutes.</div>
        </div>
      )}
      {needUnlock && (
        <ShellUnlock
          onUnlocked={() => {
            setNeedUnlock(false)
            void connect()
          }}
        />
      )}
      {err && <div className="settings-err" role="alert">{err}</div>}
    </section>
  )
}
