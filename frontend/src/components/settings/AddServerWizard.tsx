import { useEffect, useRef, useState, type ReactNode, type RefObject } from 'react'
import { ApiError, deployerApi } from '../../api/client'
import type { DeployServer, DeployServerInfo } from '../../types'
import { copyText } from '../copyText'
import { message } from './WebhooksTab'

/** Run on the server, as root, to read the key TeamAI scanned (the scan asks for ed25519 too). */
export const COMPARE_COMMAND = 'ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub'
export const NOT_YOURS = 'Do not continue: the server that answered is not the one you prepared'
export const KEY_CHANGED = "The server's host key changed. Continue only if you reinstalled or re-keyed it."
export const COPY_FAILED = 'Copy failed: select the text and copy it'
const NAME_RE = /^[a-z][a-z0-9-]{0,15}$/
const NAME_RULE = 'a server name is a lowercase letter then up to 15 lowercase letters, digits or dashes'

/** `team-ai@host:port`, with an IPv6 address in brackets. */
export function login(address: string | undefined, port: number | undefined): string {
  const a = address ?? '?'
  return `team-ai@${a.includes(':') ? `[${a}]` : a}:${port ?? 22}`
}

/** Copy with the fallback for plain-http addresses; when nothing copies, says so and selects `target`. */
export function CopyButton({ text, label, target }: { text: string; label: string; target: RefObject<HTMLElement | null> }) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle')
  const copy = async () => {
    if (await copyText(text)) return setState('copied')
    setState('failed')
    const el = target.current
    const sel = window.getSelection()
    if (el && sel) sel.selectAllChildren(el)
  }
  return (
    <span className="deployed-copy">
      <button type="button" aria-label={label} onClick={() => void copy()}>
        {state === 'copied' ? 'Copied' : 'Copy'}
      </button>
      {state === 'failed' && (
        <span className="settings-err" role="status">
          {COPY_FAILED}
        </span>
      )}
    </span>
  )
}

type Step = 1 | 2 | 3 | 4
const TITLES: Record<Step, string> = {
  1: 'Where it is',
  2: 'Prepare it, once, as root',
  3: 'Check the connection',
  4: 'Connected',
}

function Alert({ text, children }: { text: string | null; children?: ReactNode }) {
  if (!text) return null
  return (
    <div className="settings-err deployed-alert" role="alert">
      {text}
      {children}
    </div>
  )
}

/** A refusal that means TeamAI's key could not log in or the server did not answer: most often the
 * script did not finish. */
function setupUnfinished(e: unknown): boolean {
  return (e instanceof ApiError && e.status === 502) || /publickey/i.test(message(e))
}

/** Settings → Deployed → Add a server: four steps in order, one open at a time. `resume` starts at
 * step 2 for a server added earlier and left part-way; a server whose host key changed starts at a
 * re-check instead (step 2 without the script). */
export function AddServerWizard({ resume, onChanged }: { resume?: DeployServer | null; onChanged: () => void }) {
  const recheck = resume?.state === 'host_key_changed'
  const [step, setStep] = useState<Step>(resume ? 2 : 1)
  const [server, setServer] = useState<DeployServer | null>(resume ?? null)
  const [name, setName] = useState('')
  const [address, setAddress] = useState('')
  const [port, setPort] = useState('22')
  const [script, setScript] = useState<string | null>(null)
  const [fingerprint, setFingerprint] = useState<string | null>(null)
  const [info, setInfo] = useState<DeployServerInfo | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [scriptTry, setScriptTry] = useState(0)
  const [scriptFailed, setScriptFailed] = useState(false)
  const [confirmFailed, setConfirmFailed] = useState<'other' | 'unfinished' | null>(null)
  const scriptRef = useRef<HTMLPreElement>(null)
  const compareRef = useRef<HTMLPreElement>(null)

  const serverName = server?.name
  useEffect(() => {
    if (recheck || step !== 2 || !serverName || script !== null) return
    let live = true
    deployerApi
      .setupScript(serverName)
      .then((s) => live && setScript(s))
      .catch((e) => {
        if (!live) return
        setError(message(e))
        setScriptFailed(true)
      })
    return () => {
      live = false
    }
  }, [recheck, step, serverName, script, scriptTry])

  const retryScript = () => {
    setError(null)
    setScriptFailed(false)
    setScriptTry((n) => n + 1)
  }

  const act = async (call: () => Promise<void>) => {
    setBusy(true)
    setError(null)
    try {
      await call()
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
    }
  }

  const add = () => {
    const wanted = name.trim()
    const where = address.trim()
    const p = Number(port)
    if (!NAME_RE.test(wanted)) return setError(wanted === '' ? 'Give the server a name.' : NAME_RULE)
    if (wanted === 'local') return setError('the name local is this machine\'s')
    if (!where) return setError('Give the server an address.')
    if (!Number.isInteger(p) || p < 1 || p > 65535) return setError('The SSH port is a number from 1 to 65535.')
    void act(async () => {
      setServer(await deployerApi.addServer(wanted, where, p))
      setStep(2)
      onChanged()
    })
  }

  const check = () =>
    void act(async () => {
      if (!server) return
      setConfirmFailed(null)
      setFingerprint(await deployerApi.scan(server.name))
      setStep(3)
      onChanged()
    })

  const matches = async () => {
    if (!server || !fingerprint) return
    setBusy(true)
    setError(null)
    setConfirmFailed(null)
    try {
      const row = await deployerApi.confirm(server.name, fingerprint)
      setServer(row)
      setInfo(row.info ?? null)
      setStep(4)
    } catch (e) {
      setError(message(e))
      setConfirmFailed(setupUnfinished(e) ? 'unfinished' : 'other')
    } finally {
      setBusy(false)
      onChanged()
    }
  }

  const doesNot = () => {
    setFingerprint(null)
    setConfirmFailed(null)
    setStep(2)
    setError(NOT_YOURS)
  }

  const backToScript = () => {
    setConfirmFailed(null)
    setError(null)
    setFingerprint(null)
    setStep(2)
  }

  const again = () => {
    setStep(1)
    setServer(null)
    setName('')
    setAddress('')
    setPort('22')
    setScript(null)
    setFingerprint(null)
    setInfo(null)
    setError(null)
    setConfirmFailed(null)
  }

  const summary = (s: Step): string => {
    if (s === 1 && server) return `${server.name} — ${login(server.address, server.port)}`
    if (s === 2) return recheck ? 'Re-checked' : 'Prepared as root'
    if (s === 3) return 'Host key checked'
    return ''
  }

  const head = (s: Step) => (
    <div className="deployed-step-h">
      <span className="deployed-step-n">{s}</span>
      <span className="deployed-step-t">{s === 2 && recheck ? 'The host key changed' : TITLES[s]}</span>
      {s < step && <span className="deployed-step-sum">{summary(s)}</span>}
    </div>
  )

  return (
    <section className="deployed-wizard" aria-label="Add a server">
      <h3>Add a server</h3>
      <p className="settings-hint">Four steps, in this order. Do each one before you go to the next.</p>
      <ol className="deployed-steps">
        {([1, 2, 3, 4] as Step[]).map((s) => (
          <li
            key={s}
            className={s === step ? 'deployed-step deployed-step-open' : s < step ? 'deployed-step deployed-step-done' : 'deployed-step deployed-step-later'}
            aria-current={s === step ? 'step' : undefined}
          >
            {head(s)}
            {s === step && s === 1 && (
              <div className="deployed-step-b">
                <p className="settings-hint">
                  First, tell TeamAI which server to add. Nothing runs on the server yet: you prepare it in step 2.
                </p>
                <div className="settings-edit deployed-form">
                  <label htmlFor="srv-new-name">Name</label>
                  <input id="srv-new-name" aria-label="Server name" value={name} placeholder="e.g. box" onChange={(e) => setName(e.target.value)} />
                  <div className="settings-hint">Your name for it: lowercase letters, digits and dashes.</div>
                  <label htmlFor="srv-new-address">Address</label>
                  <input
                    id="srv-new-address"
                    aria-label="Server address"
                    value={address}
                    placeholder="e.g. server.example or 192.0.2.10"
                    spellCheck={false}
                    onChange={(e) => setAddress(e.target.value)}
                  />
                  <label htmlFor="srv-new-port">SSH port</label>
                  <input
                    id="srv-new-port"
                    aria-label="SSH port"
                    inputMode="numeric"
                    value={port}
                    onChange={(e) => setPort(e.target.value)}
                  />
                  <div className="settings-edit-actions settings-edit-go">
                    <button type="button" disabled={busy} onClick={add}>
                      Add the server and continue
                    </button>
                  </div>
                </div>
              </div>
            )}
            {s === step && s === 2 && recheck && (
              <div className="deployed-step-b">
                <p className="deployed-warn">{KEY_CHANGED}</p>
                <div className="settings-edit-actions">
                  <button type="button" disabled={busy} onClick={check}>
                    Check the connection
                  </button>
                </div>
              </div>
            )}
            {s === step && s === 2 && !recheck && (
              <div className="deployed-step-b">
                <p>
                  <strong>Log in to the server as root, the way you usually do.</strong> Then paste this script into
                  that root shell and run it.
                </p>
                <div className="deployed-cmd">
                  <pre ref={scriptRef} data-testid="setup-script">
                    {script ?? (scriptFailed ? 'The script did not load.' : 'Loading the script…')}
                  </pre>
                  {script !== null && <CopyButton text={script} label="Copy the setup script" target={scriptRef} />}
                  {scriptFailed && (
                    <button type="button" onClick={retryScript}>
                      Retry
                    </button>
                  )}
                </div>
                <p className="settings-hint">
                  It creates the user team-ai (no sudo), installs what packages need, and lets TeamAI's key run only the
                  deploy command; running it again is safe.
                </p>
                <p className="settings-hint">When the script has finished on the server, come back here:</p>
                <div className="settings-edit-actions">
                  <button type="button" disabled={busy || script === null} onClick={check}>
                    I ran it — check the connection
                  </button>
                </div>
              </div>
            )}
            {s === step && s === 3 && (
              <div className="deployed-step-b">
                <p>The server answered with this host key:</p>
                <code className="deployed-fp">{fingerprint}</code>
                <p>
                  To be sure it is your server, run this on the server as root and compare the SHA256 part it
                  prints with the one above:
                </p>
                <div className="deployed-cmd">
                  <pre ref={compareRef} data-testid="compare-command">
                    {COMPARE_COMMAND}
                  </pre>
                  <CopyButton text={COMPARE_COMMAND} label="Copy the compare command" target={compareRef} />
                </div>
                <div className="settings-edit-actions">
                  <button type="button" disabled={busy} onClick={() => void matches()}>
                    It matches
                  </button>
                  {confirmFailed && (
                    <button type="button" className="settings-ghost" disabled={busy} onClick={check}>
                      Check again
                    </button>
                  )}
                  <button type="button" className="settings-ghost settings-danger" disabled={busy} onClick={doesNot}>
                    It doesn't
                  </button>
                </div>
              </div>
            )}
            {s === step && s === 4 && (
              <div className="deployed-step-b">
                <p>
                  TeamAI pinned the server's host key and can deploy to {server ? login(server.address, server.port) : 'it'}. A
                  later connection that sees another key is refused.
                </p>
                {info && (
                  <p className="settings-hint">
                    {info.distro} · Python {info.python} · deploy command v{info.helper}
                  </p>
                )}
                <p className="settings-hint">Before the first deploy, set TeamAI's address for this server in its row.</p>
                <div className="settings-edit-actions">
                  <button type="button" onClick={again}>
                    Add another server
                  </button>
                </div>
              </div>
            )}
            {s === step && (
              <Alert text={error}>
                {s === 3 && confirmFailed === 'unfinished' && !recheck && (
                  <div>
                    If the script did not finish,{' '}
                    <button type="button" className="deployed-link" onClick={backToScript}>
                      go back to step 2
                    </button>
                  </div>
                )}
              </Alert>
            )}
          </li>
        ))}
      </ol>
    </section>
  )
}
