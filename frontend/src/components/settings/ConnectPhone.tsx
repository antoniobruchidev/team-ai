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

/** Connect phone: mints a one-use pair link and shows it as a QR code. A link on localhost (the
 *  page was opened on this machine and HARNESS_PUBLIC_URL is unset) would never open on the phone:
 *  then no QR code, and a field for the address the phone reaches TeamAI at. */
export function ConnectPhone() {
  const [link, setLink] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [needUnlock, setNeedUnlock] = useState(false)
  const [ask, setAsk] = useState(false) // the link was on loopback: ask for the address
  const [address, setAddress] = useState('')
  const [typed, setTyped] = useState<string | null>(null) // the address the last request used

  const connect = async (base: string | null = typed) => {
    setBusy(true)
    setErr(null)
    try {
      // behind a proxy the server knows its own address; then HARNESS_PUBLIC_URL; else this page's own
      const r = base ? await devicesApi.pairCode(base, true) : await devicesApi.pairCode(window.location.origin)
      if (r.loopback) {
        setLink(null)
        setAsk(true)
        if (!address && r.public_url) setAddress(r.public_url)
      } else {
        setLink(r.url)
        setAsk(false)
      }
    } catch (e) {
      setLink(null)
      // the shell is on and this device is locked: the password, then the same request again
      if (isShellLocked(e)) setNeedUnlock(true)
      else {
        setErr(shellMessage(e))
        setAsk(true) // a refused base (e.g. a malformed HARNESS_PUBLIC_URL): typing the address still works
      }
    } finally {
      setBusy(false)
    }
  }

  const submitAddress = () => {
    const base = address.trim()
    if (!base) return
    setTyped(base)
    void connect(base)
  }

  return (
    <section className="settings-prov" aria-label="Connect phone">
      <div className="settings-prov-h">
        <button type="button" className="settings-ghost" disabled={busy} onClick={() => void connect()}>
          Connect phone
        </button>
      </div>
      {ask && (
        <div className="settings-prov-b">
          <label className="settings-hint">
            Address the phone reaches TeamAI at
            <input
              type="url"
              value={address}
              placeholder="https://<machine>.<tailnet>.ts.net:7443"
              onChange={(e) => setAddress(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter') submitAddress() }}
            />
          </label>
          <div className="settings-hint">Set HARNESS_PUBLIC_URL in .env to your Tailscale address, or type it here.</div>
          <button type="button" className="settings-ghost" disabled={busy || !address.trim()} onClick={submitAddress}>
            Make link
          </button>
        </div>
      )}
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
