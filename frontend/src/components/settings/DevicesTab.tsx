import { useCallback, useEffect, useState } from 'react'
import { type Device, devicesApi, isShellLocked } from '../../api/client'
import ShellUnlock, { shellMessage } from '../shell/ShellUnlock'
import { ConnectPhone } from './ConnectPhone'

/** Replaced in tests: jsdom cannot reload. */
export const page = { reload: () => window.location.reload() }

const when = (t: number) => new Date(t * 1000).toLocaleString()

function Pending({ d, run }: { d: Device; run: (f: () => Promise<unknown>) => void }) {
  const [name, setName] = useState(d.name)
  return (
    <div className="settings-prov" data-testid="device-row" data-status="pending">
      <div className="settings-prov-h">
        <input aria-label="Device name" value={name} onChange={(e) => setName(e.target.value)} />
        <button type="button" className="settings-ghost" disabled={!name.trim()} onClick={() => run(() => devicesApi.allow(d.id, name.trim()))}>
          Allow
        </button>
        <button type="button" className="settings-ghost settings-danger" onClick={() => run(() => devicesApi.deny(d.id))}>
          Deny
        </button>
      </div>
      <div className="settings-hint">
        first seen {when(d.first_seen)} · {d.ip}
        {d.tailscale_login ? ` · ${d.tailscale_login}` : ''} · {d.user_agent}
      </div>
    </div>
  )
}

function Known({ d, run }: { d: Device; run: (f: () => Promise<unknown>, done?: string) => void }) {
  return (
    <div className="settings-prov" data-testid="device-row" data-status={d.status}>
      <div className="settings-prov-h">
        <span className="settings-prov-name">{d.name}</span>
        {d.status === 'denied' && <span className="settings-hint">denied</span>}
        <button
          type="button"
          className="settings-ghost"
          onClick={() => {
            const n = window.prompt('Rename device', d.name)
            if (n && n.trim() && n.trim() !== d.name) run(() => devicesApi.rename(d.id, n.trim()))
          }}
        >
          Rename
        </button>
        {d.status === 'allowed' && (
          <button
            type="button"
            className="settings-ghost"
            title="After five wrong shell passwords a device is locked out; clear it here"
            onClick={() => run(() => devicesApi.clearLockout(d.id), 'Lockout cleared.')}
          >
            Clear lockout
          </button>
        )}
        <button type="button" className="settings-ghost settings-danger" onClick={() => run(() => devicesApi.forget(d.id))}>
          Forget
        </button>
      </div>
      <div className="settings-hint">
        last seen {when(d.last_seen)}
        {d.returned_after_silence && ' · returned after silence'}
      </div>
    </div>
  )
}

/** What a press says is at the top of the tab, and the button may be far below it: without this nothing seems to happen. */
const intoView = (el: HTMLElement | null) => el?.scrollIntoView?.({ block: 'center' })
const askHere = (el: HTMLElement | null) => {
  intoView(el)
  el?.querySelector('input')?.focus({ preventScroll: true })
}

/** Settings → Devices: who may reach TeamAI over the network. */
export function DevicesTab() {
  const [devices, setDevices] = useState<Device[] | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [confirmRotate, setConfirmRotate] = useState(false)
  const [confirmSignOut, setConfirmSignOut] = useState(false)
  const [token, setToken] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  // a refused action waiting for the shell password, run again after the unlock
  const [notice, setNotice] = useState<string | null>(null)
  const [retry, setRetry] = useState<(() => void) | null>(null)

  const load = useCallback(async () => {
    try {
      setDevices(await devicesApi.list())
      setErr(null)
    } catch (e) {
      setErr(shellMessage(e))
    }
  }, [])
  useEffect(() => {
    void load()
  }, [load])

  const refused = (e: unknown, again: () => void) => {
    if (isShellLocked(e)) setRetry(() => again)
    else setErr(shellMessage(e))
  }

  const run = (f: () => Promise<unknown>, done?: string) => {
    setErr(null)
    setNotice(null)
    f().then(
      () => {
        if (done) setNotice(done)
        return load()
      },
      (e) => refused(e, () => run(f, done)),
    )
  }

  const rotate = async () => {
    setConfirmRotate(false)
    setErr(null)
    try {
      setToken(await devicesApi.rotate())
      setCopied(false)
      await load()
    } catch (e) {
      refused(e, () => void rotate())
    }
  }

  const signOut = async () => {
    setConfirmSignOut(false)
    setErr(null)
    try {
      await devicesApi.signOutBrowsers()
      page.reload()
    } catch (e) {
      refused(e, () => void signOut())
    }
  }

  const pending = (devices ?? []).filter((d) => d.status === 'pending')
  const known = (devices ?? []).filter((d) => d.status !== 'pending')

  return (
    <div className="settings-devices">
      {err && <div ref={intoView} className="settings-err" role="alert">{err}</div>}
      {notice && <div className="settings-hint" role="status">{notice}</div>}
      {retry && (
        <div ref={askHere}>
          <div className="settings-hint">From another device this needs the shell password.</div>
          <ShellUnlock
            onUnlocked={() => {
              setRetry(null)
              retry()
            }}
          />
        </div>
      )}
      <ConnectPhone />
      {devices && devices.length === 0 && <div className="settings-none">No devices yet.</div>}
      {pending.map((d) => <Pending key={d.id} d={d} run={run} />)}
      {known.map((d) => <Known key={d.id} d={d} run={run} />)}
      <section className="settings-prov" aria-label="Phone token">
        {token ? (
          <div role="status">
            <code>{token}</code>
            <button
              type="button"
              className="settings-ghost"
              onClick={() => void navigator.clipboard?.writeText(token).then(() => setCopied(true), () => {})}
            >
              {copied ? 'Copied' : 'Copy'}
            </button>
            <button type="button" className="settings-ghost" aria-label="Close token" onClick={() => setToken(null)}>×</button>
            <div className="settings-hint">Copy it now: it is not shown again.</div>
          </div>
        ) : confirmRotate ? (
          <div>
            <div className="settings-hint">
              A new phone token replaces the old one, and every device but this one is forgotten.
            </div>
            <button type="button" className="settings-ghost settings-danger" onClick={() => void rotate()}>Rotate</button>
            <button type="button" className="settings-ghost" onClick={() => setConfirmRotate(false)}>Cancel</button>
          </div>
        ) : (
          <button type="button" className="settings-ghost" onClick={() => setConfirmRotate(true)}>Rotate phone token</button>
        )}
      </section>
      <section className="settings-prov" aria-label="Browsers">
        {confirmSignOut ? (
          <div>
            <div className="settings-hint">
              Every browser that is signed in to TeamAI has to sign in again, this one too. The phone app stays signed in.
            </div>
            <button type="button" className="settings-ghost settings-danger" onClick={() => void signOut()}>Sign out</button>
            <button type="button" className="settings-ghost" onClick={() => setConfirmSignOut(false)}>Cancel</button>
          </div>
        ) : (
          <button type="button" className="settings-ghost" onClick={() => setConfirmSignOut(true)}>Sign out all browsers</button>
        )}
      </section>
    </div>
  )
}
