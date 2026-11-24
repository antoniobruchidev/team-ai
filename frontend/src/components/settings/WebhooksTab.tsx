import { useCallback, useEffect, useState } from 'react'
import { ApiError, api } from '../../api/client'
import type { Destination, Webhook, WorkflowListItem } from '../../types'
import { shortId } from '../runpanel/format'
import { openRun } from '../workflowActions'

export const COPY_NOW = 'Copy it now: it is not shown again.'
export const ROTATE_WARNING = 'Senders using the old secret stop working.'
export const DELETE_WARNING = 'Posts to this webhook are refused once it is deleted.'

/** How a sender signs a post: placeholders only. */
const SIGN_EXAMPLE = `POST /hooks/<name>
Content-Type: application/json
X-TeamAI-Timestamp: <unix seconds>
X-TeamAI-Signature: sha256=<hex of HMAC-SHA256(<secret>, "<timestamp>." + raw body)>

The timestamp must be within 5 minutes of now. The body is at most 256 KB.
Each signed post is accepted once.`

const text = (v: unknown) => (typeof v === 'string' && v ? v : null)

/** The server's reason for a refusal: a pydantic list's messages, or an object body's own text. */
export function message(e: unknown): string {
  if (e instanceof ApiError) {
    const d = e.detail
    if (Array.isArray(d)) {
      const msgs = d.map((x) => text((x as { msg?: unknown } | null)?.msg)).filter((m): m is string => m !== null)
      if (msgs.length) return msgs.join('; ')
    } else if (d && typeof d === 'object') {
      const o = d as Record<string, unknown>
      const t = text(o.detail) ?? text(o.message) ?? text(o.hint) ?? text(o.error)
      if (t) return t
    }
  }
  return e instanceof Error ? e.message : String(e)
}

/** A secret field the owner can reveal to check what they pasted. */
export function SecretInput({ id, label, value, placeholder, onChange }: {
  id: string
  label: string
  value: string
  placeholder?: string
  onChange: (v: string) => void
}) {
  const [shown, setShown] = useState(false)
  return (
    <div className="settings-secret-in">
      <input
        id={id}
        aria-label={label}
        type={shown ? 'text' : 'password'}
        autoComplete="new-password"
        data-1p-ignore
        data-lpignore="true"
        spellCheck={false}
        value={value}
        placeholder={placeholder}
        onChange={(e) => onChange(e.target.value)}
      />
      <button type="button" className="settings-ghost" aria-pressed={shown} onClick={() => setShown(!shown)}>
        {shown ? 'Hide' : 'Show'}
      </button>
    </div>
  )
}

export function SecretBox({ secret, hint, onClose }: { secret: string; hint?: string | null; onClose: () => void }) {
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(secret)
      setCopied(true)
    } catch {
      setCopied(false) // clipboard blocked: the secret is still selectable
    }
  }
  return (
    <div className="settings-prov" role="status">
      <code>{secret}</code>
      <button type="button" aria-label="Copy secret" onClick={() => void copy()}>
        {copied ? 'Copied' : 'Copy'}
      </button>
      <button type="button" className="settings-ghost" aria-label="Close secret" onClick={onClose}>
        ×
      </button>
      <div className="settings-hint">{COPY_NOW}</div>
      {hint && <div className="settings-hint">{hint}</div>}
    </div>
  )
}

const postLine = (p: Webhook['posts'][number]) =>
  `${new Date(p.at * 1000).toLocaleString()}  ${p.status} ${p.outcome}${p.count > 1 ? ` ×${p.count}` : ''}`

function WebhookRow({
  hook,
  workflowName,
  workflows,
  onChanged,
  onSecret,
  onClose,
}: {
  hook: Webhook
  workflowName: string
  workflows: WorkflowListItem[]
  onChanged: () => Promise<void>
  onSecret: (secret: string, hint?: string | null) => void
  onClose?: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [confirm, setConfirm] = useState<'rotate' | 'delete' | null>(null)
  const act = async (call: () => Promise<void>) => {
    setBusy(true)
    setError(null)
    try {
      await call()
      setConfirm(null)
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <section className="settings-prov" role="group" aria-label={hook.name}>
      <div className="settings-prov-h">
        <span className="settings-prov-name">{hook.name}</span>
        <select
          aria-label={`Workflow of ${hook.name}`}
          title="Move this webhook to another workflow: its address and secret stay"
          value={hook.slug}
          disabled={busy}
          onChange={(e) => {
            const slug = e.target.value
            void act(async () => { await api.putWebhook(hook.name, slug, hook.enabled); await onChanged() })
          }}
        >
          {!workflows.some((w) => w.slug === hook.slug) && <option value={hook.slug}>{workflowName}</option>}
          {workflows.map((w) => (
            <option key={w.slug} value={w.slug}>
              {w.name}
            </option>
          ))}
        </select>
        <label className="settings-switch">
          <input
            type="checkbox"
            aria-label="Enabled"
            checked={hook.enabled}
            disabled={busy}
            onChange={() => void act(async () => { await api.putWebhook(hook.name, hook.slug, !hook.enabled); await onChanged() })}
          />
          On
        </label>
        <button type="button" className="settings-ghost" disabled={busy} onClick={() => setConfirm('rotate')}>
          Rotate
        </button>
        <button type="button" className="settings-ghost settings-danger" disabled={busy} onClick={() => setConfirm('delete')}>
          Delete
        </button>
      </div>
      {confirm && (
        <div className="settings-hint">
          {confirm === 'rotate' ? ROTATE_WARNING : DELETE_WARNING}{' '}
          <button
            type="button"
            aria-label={`Confirm ${confirm}`}
            disabled={busy}
            onClick={() =>
              void act(async () => {
                if (confirm === 'rotate') {
                  const r = await api.rotateWebhook(hook.name)
                  onSecret(r.secret, r.hint)
                }
                else {
                  await api.deleteWebhook(hook.name)
                  await onChanged()
                }
              })
            }
          >
            {confirm === 'rotate' ? 'Rotate secret' : 'Delete webhook'}
          </button>
          <button type="button" className="settings-ghost" onClick={() => setConfirm(null)}>
            Cancel
          </button>
        </div>
      )}
      <div className="settings-prov-b">
        {hook.posts.length === 0 && <div className="settings-none">No posts yet.</div>}
        {hook.posts.map((p, i) => (
          <div key={i} className="settings-hint">
            {postLine(p)}
            {p.status === 202 && p.run_id && (
              <>
                {' '}
                <button
                  type="button"
                  className="settings-ghost"
                  aria-label={`Open run #${shortId(p.run_id)}`}
                  onClick={() =>
                    void act(async () => {
                      await openRun(hook.slug, p.run_id as string)
                      onClose?.() // the run is on the canvas behind Settings
                    })
                  }
                >
                  #{shortId(p.run_id)}
                </button>
              </>
            )}
          </div>
        ))}
      </div>
      {error && (
        <div className="settings-err" role="alert">
          {error}
        </div>
      )}
    </section>
  )
}

const DESTINATION_DELETE_WARNING = 'Webhook post nodes that name this destination fail until it is added again.'

function DestinationRow({ dest, onChanged }: { dest: Destination; onChanged: () => Promise<void> }) {
  const [mode, setMode] = useState<'edit' | 'delete' | null>(null)
  const [url, setUrl] = useState(dest.url)
  const [secret, setSecret] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const act = async (call: () => Promise<unknown>) => {
    setBusy(true)
    setError(null)
    try {
      await call()
      setMode(null)
      setSecret('')
      await onChanged()
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <section className="settings-prov" role="group" aria-label={`Destination ${dest.name}`}>
      <div className="settings-prov-h">
        <span className="settings-prov-name">{dest.name}</span>
        <span className="settings-hint">{dest.url}</span>
        <button type="button" className="settings-ghost" disabled={busy} onClick={() => { setUrl(dest.url); setMode('edit') }}>
          Edit
        </button>
        <button type="button" className="settings-ghost settings-danger" disabled={busy} onClick={() => setMode('delete')}>
          Delete
        </button>
      </div>
      {mode === 'edit' && (
        <div className="settings-edit">
          <label htmlFor={`dest-${dest.name}-url`}>Address</label>
          <input id={`dest-${dest.name}-url`} aria-label="Destination URL" value={url} onChange={(e) => setUrl(e.target.value)} />
          <label htmlFor={`dest-${dest.name}-secret`}>New secret</label>
          <SecretInput
            id={`dest-${dest.name}-secret`}
            label="New secret (optional)"
            value={secret}
            placeholder="leave empty to keep the secret"
            onChange={setSecret}
          />
          <div className="settings-edit-actions settings-edit-go">
            <button type="button" disabled={busy} onClick={() => void act(() => api.putDestination(dest.name, url.trim(), secret || undefined))}>
              Save destination
            </button>
            <button type="button" className="settings-ghost" onClick={() => { setMode(null); setSecret('') }}>
              Cancel
            </button>
          </div>
        </div>
      )}
      {mode === 'delete' && (
        <div className="settings-hint">
          {DESTINATION_DELETE_WARNING}{' '}
          <button type="button" aria-label="Confirm delete destination" disabled={busy} onClick={() => void act(() => api.deleteDestination(dest.name))}>
            Delete destination
          </button>
          <button type="button" className="settings-ghost" onClick={() => setMode(null)}>
            Cancel
          </button>
        </div>
      )}
      {error && (
        <div className="settings-err" role="alert">
          {error}
        </div>
      )}
    </section>
  )
}

/** Where a Webhook post node sends: a name, an address and a write-only signing secret. */
function DestinationsBlock() {
  const [dests, setDests] = useState<Destination[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [name, setName] = useState('')
  const [url, setUrl] = useState('')
  const [secret, setSecret] = useState('')
  const [addError, setAddError] = useState<string | null>(null)
  const load = useCallback(async () => {
    try {
      setDests(await api.destinations())
      setError(null)
    } catch (e) {
      setError(message(e))
    }
  }, [])
  useEffect(() => {
    void load()
  }, [load])
  const add = async () => {
    const wanted = name.trim()
    if (!wanted) return setAddError('Give the destination a name.')
    if (!url.trim()) return setAddError('Give the destination an address.')
    if (!secret) return setAddError('Give the destination a secret.')
    if (dests?.some((d) => d.name === wanted)) return setAddError(`a destination named ${wanted} exists`)
    setAddError(null)
    try {
      await api.putDestination(wanted, url.trim(), secret)
      setName('')
      setUrl('')
      setSecret('')
      await load()
    } catch (e) {
      setAddError(message(e))
    }
  }
  return (
    <section aria-label="Destinations">
      <h3>Destinations</h3>
      <p className="settings-hint">
        Where a Webhook post node sends: a name the node picks, the address it posts to, and the secret it
        signs with (the receiver's webhook secret).
      </p>
      <div className="settings-edit">
        <label htmlFor="dest-new-name">Name</label>
        <input id="dest-new-name" aria-label="Destination name" value={name} placeholder="e.g. alerts" onChange={(e) => setName(e.target.value)} />
        <label htmlFor="dest-new-url">Address</label>
        <input
          id="dest-new-url"
          aria-label="New destination URL"
          value={url}
          placeholder="e.g. https://host/hooks/name"
          onChange={(e) => setUrl(e.target.value)}
        />
        <label htmlFor="dest-new-secret">Secret</label>
        <SecretInput id="dest-new-secret" label="New destination secret" value={secret} onChange={setSecret} />
        <div className="settings-edit-actions settings-edit-go">
          <button type="button" onClick={() => void add()}>
            Add destination
          </button>
        </div>
      </div>
      {addError && (
        <div className="settings-err" role="alert">
          {addError}
        </div>
      )}
      {error && (
        <div className="settings-err" role="alert">
          {error}
          <button type="button" onClick={() => void load()}>
            Retry
          </button>
        </div>
      )}
      {dests && dests.length === 0 && <div className="settings-none">No destinations yet.</div>}
      {dests?.map((d) => (
        <DestinationRow key={d.name} dest={d} onChanged={load} />
      ))}
    </section>
  )
}

/** Settings → Webhooks: the signed endpoints that start a workflow. */
export function WebhooksTab({ onClose }: { onClose?: () => void } = {}) {
  const [hooks, setHooks] = useState<Webhook[] | null>(null)
  const [workflows, setWorkflows] = useState<WorkflowListItem[]>([])
  const [error, setError] = useState<string | null>(null)
  const [name, setName] = useState('')
  const [slug, setSlug] = useState('')
  const [newError, setNewError] = useState<string | null>(null)
  const [secret, setSecret] = useState<string | null>(null)
  const [secretHint, setSecretHint] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      setHooks(await api.webhooks())
      setError(null)
    } catch (e) {
      setError(message(e))
    }
  }, [])
  useEffect(() => {
    void load()
    api.workflows().then(setWorkflows).catch((e) => setError(message(e)))
  }, [load])

  const chosen = slug || workflows[0]?.slug || ''
  const create = async () => {
    const wanted = name.trim()
    if (!wanted) return setNewError('Give the webhook a name.')
    if (!chosen) return setNewError('There is no workflow to start.')
    if (hooks?.some((h) => h.name === wanted)) return setNewError(`a webhook named ${wanted} exists`)
    setNewError(null)
    try {
      const made = await api.putWebhook(wanted, chosen, true)
      setName('')
      if (made.secret) {
        setSecret(made.secret)
        setSecretHint(null)
      }
      await load()
    } catch (e) {
      setNewError(message(e))
    }
  }

  return (
    <div className="settings-panel">
      <div className="settings-toolbar">
        <input
          aria-label="Webhook name"
          value={name}
          placeholder="e.g. deploy"
          onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') void create()
          }}
        />
        <select aria-label="Workflow" value={chosen} onChange={(e) => setSlug(e.target.value)}>
          {workflows.map((w) => (
            <option key={w.slug} value={w.slug}>
              {w.name}
            </option>
          ))}
        </select>
        <button type="button" onClick={() => void create()}>
          New webhook
        </button>
        <button type="button" className="settings-ghost" onClick={() => void load()}>
          Refresh
        </button>
      </div>
      {newError && (
        <div className="settings-err" role="alert">
          {newError}
        </div>
      )}
      {error && (
        <div className="settings-err" role="alert">
          {error}
          <button type="button" onClick={() => void load()}>
            Retry
          </button>
        </div>
      )}
      {secret && <SecretBox secret={secret} hint={secretHint} onClose={() => setSecret(null)} />}
      <details>
        <summary>How to sign a post</summary>
        <pre data-testid="sign-example" className="settings-hint">
          {SIGN_EXAMPLE}
        </pre>
      </details>
      {hooks && (
        <div className="settings-scroll">
          {hooks.length === 0 && <div className="settings-none">No webhooks yet.</div>}
          {hooks.map((h) => (
            <WebhookRow
              key={h.name}
              hook={h}
              workflowName={workflows.find((w) => w.slug === h.slug)?.name ?? h.slug}
              workflows={workflows}
              onChanged={load}
              onSecret={(value, hint) => {
                setSecret(value)
                setSecretHint(hint ?? null)
              }}
              onClose={onClose}
            />
          ))}
        </div>
      )}
      <DestinationsBlock />
    </div>
  )
}
