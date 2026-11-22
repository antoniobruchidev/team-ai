import { useCallback, useEffect, useState } from 'react'
import { api } from '../../api/client'
import type { Webhook, WorkflowListItem } from '../../types'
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

const message = (e: unknown) => (e instanceof Error ? e.message : String(e))

function SecretBox({ secret, onClose }: { secret: string; onClose: () => void }) {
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
    </div>
  )
}

const postLine = (p: Webhook['posts'][number]) =>
  `${new Date(p.at * 1000).toLocaleString()}  ${p.status} ${p.outcome}${p.count > 1 ? ` ×${p.count}` : ''}`

function WebhookRow({
  hook,
  workflowName,
  onChanged,
  onSecret,
  onClose,
}: {
  hook: Webhook
  workflowName: string
  onChanged: () => Promise<void>
  onSecret: (secret: string) => void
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
        <span className="settings-chip">{workflowName}</span>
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
                if (confirm === 'rotate') onSecret((await api.rotateWebhook(hook.name)).secret)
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

/** Settings → Webhooks: the signed endpoints that start a workflow. */
export function WebhooksTab({ onClose }: { onClose?: () => void } = {}) {
  const [hooks, setHooks] = useState<Webhook[] | null>(null)
  const [workflows, setWorkflows] = useState<WorkflowListItem[]>([])
  const [error, setError] = useState<string | null>(null)
  const [name, setName] = useState('')
  const [slug, setSlug] = useState('')
  const [newError, setNewError] = useState<string | null>(null)
  const [secret, setSecret] = useState<string | null>(null)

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
      if (made.secret) setSecret(made.secret)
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
      {secret && <SecretBox secret={secret} onClose={() => setSecret(null)} />}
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
              onChanged={load}
              onSecret={setSecret}
              onClose={onClose}
            />
          ))}
        </div>
      )}
    </div>
  )
}
