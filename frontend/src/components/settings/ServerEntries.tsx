import { useEffect, useState } from 'react'
import { api, deployerApi } from '../../api/client'
import type { DeployServer, ServerFolder, ServerService } from '../../types'
import { message } from './WebhooksTab'

export const ENTRIES_NOTE = 'Changes reach a package at its next deploy, update or settings push.'

/** A server's Services list: which of the owner's local services a package there can reach, and at what address. */
function ServerServices({ server, onChanged }: { server: DeployServer; onChanged: () => void }) {
  const entries = server.services ?? []
  const [open, setOpen] = useState(false)
  const [id, setId] = useState('')
  const [reachable, setReachable] = useState(true)
  const [address, setAddress] = useState('')
  const [takesKey, setTakesKey] = useState(false)
  const [editing, setEditing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [known, setKnown] = useState<string[]>([])
  const pre = `srv-${server.name}-svc`

  useEffect(() => {
    if (!open) return
    let live = true
    api
      .services()
      .then((r) => live && setKnown((r.local_services ?? []).map((s) => s.id)))
      .catch(() => {})
    return () => {
      live = false
    }
  }, [open])

  const start = (e?: ServerService) => {
    setId(e?.id ?? '')
    setReachable(!e?.absent)
    setAddress(e?.address ?? '')
    setTakesKey(e?.takes_key ?? false)
    setEditing(!!e)
    setError(null)
    setOpen(true)
  }
  const run = async (call: () => Promise<unknown>, done?: () => void) => {
    setBusy(true)
    setError(null)
    try {
      await call()
      done?.()
      onChanged()
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
    }
  }
  const save = () =>
    run(
      () =>
        deployerApi.putService(
          server.name,
          id.trim(),
          reachable ? { address: address.trim(), takes_key: takesKey, absent: false } : { absent: true, takes_key: false },
        ),
      () => setOpen(false),
    )

  return (
    <div className="deployed-services" role="group" aria-label={`Services on ${server.name}`}>
      <h4 className="deployed-key-head">Services</h4>
      {entries.length === 0 && <div className="settings-hint">No services listed: a package here reaches none of your local services.</div>}
      {entries.map((e) => (
        <div key={e.id} className="deployed-service">
          <span className="deployed-service-id">{e.id}</span>
          <span className="settings-hint">
            {e.absent ? 'not on this server' : `${e.address ?? ''}${e.takes_key ? ' · takes a key' : ''}`}
          </span>
          <button type="button" className="settings-ghost" disabled={busy} aria-label={`Edit ${e.id}`} onClick={() => start(e)}>
            Edit
          </button>
          <button
            type="button"
            className="settings-ghost settings-danger"
            disabled={busy}
            aria-label={`Remove ${e.id}`}
            onClick={() => void run(() => deployerApi.deleteService(server.name, e.id))}
          >
            Remove
          </button>
        </div>
      ))}
      <div className="settings-hint">{ENTRIES_NOTE}</div>
      {!open && (
        <div className="settings-edit-actions">
          <button type="button" className="settings-ghost" onClick={() => start()}>
            Add a service
          </button>
        </div>
      )}
      {open && (
        <div className="settings-edit deployed-form">
          <label htmlFor={`${pre}-id`}>Service</label>
          <input
            id={`${pre}-id`}
            aria-label="Service id"
            list={`${pre}-ids`}
            value={id}
            disabled={editing}
            spellCheck={false}
            onChange={(e) => setId(e.target.value)}
          />
          <datalist id={`${pre}-ids`}>
            {known.map((k) => (
              <option key={k} value={k} />
            ))}
          </datalist>
          <label className="settings-switch deployed-check">
            <input type="radio" name={`${pre}-where`} aria-label="Reachable" checked={reachable} onChange={() => setReachable(true)} />
            Reachable
          </label>
          <label className="settings-switch deployed-check">
            <input type="radio" name={`${pre}-where`} aria-label="Not on this server" checked={!reachable} onChange={() => setReachable(false)} />
            Not on this server
          </label>
          {reachable && (
            <>
              <label htmlFor={`${pre}-address`}>Address</label>
              <input
                id={`${pre}-address`}
                aria-label="Address"
                value={address}
                placeholder="e.g. 127.0.0.1:6343"
                spellCheck={false}
                onChange={(e) => setAddress(e.target.value)}
              />
              <label className="settings-switch deployed-check">
                <input type="checkbox" aria-label="Takes a key" checked={takesKey} onChange={(e) => setTakesKey(e.target.checked)} />
                Takes a key
              </label>
            </>
          )}
          {error && (
            <div className="sf-error" role="alert">
              {error}
            </div>
          )}
          <div className="settings-edit-actions settings-edit-go">
            <button type="button" disabled={busy || !id.trim() || (reachable && !address.trim())} onClick={() => void save()}>
              Save service
            </button>
            <button type="button" className="settings-ghost" disabled={busy} onClick={() => setOpen(false)}>
              Cancel
            </button>
          </div>
        </div>
      )}
      {!open && error && (
        <div className="sf-error" role="alert">
          {error}
        </div>
      )}
    </div>
  )
}

/** A server's Folders list: named read-only folders a Storage node or a package can use from that server. */
function ServerFolders({ server, onChanged }: { server: DeployServer; onChanged: () => void }) {
  const entries = server.folders ?? []
  const [open, setOpen] = useState(false)
  const [editing, setEditing] = useState(false)
  const [name, setName] = useState('')
  const [path, setPath] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const pre = `srv-${server.name}-fld`

  const start = (e?: ServerFolder) => {
    setName(e?.name ?? '')
    setPath(e?.path ?? '')
    setEditing(!!e)
    setError(null)
    setOpen(true)
  }
  const run = async (call: () => Promise<unknown>, done?: () => void) => {
    setBusy(true)
    setError(null)
    try {
      await call()
      done?.()
      onChanged()
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
    }
  }
  const save = () =>
    run(
      () => deployerApi.putFolder(server.name, name.trim(), path.trim()),
      () => setOpen(false),
    )

  return (
    <div className="deployed-services" role="group" aria-label={`Folders on ${server.name}`}>
      <h4 className="deployed-key-head">Folders</h4>
      {entries.length === 0 && <div className="settings-hint">No folders listed: a Storage node cannot point at this server's files.</div>}
      {entries.map((e) => (
        <div key={e.name} className="deployed-service">
          <span className="deployed-service-id">{e.name}</span>
          <span className="settings-hint">{e.path}</span>
          <button type="button" className="settings-ghost" disabled={busy} aria-label={`Edit folder ${e.name}`} onClick={() => start(e)}>
            Edit
          </button>
          <button
            type="button"
            className="settings-ghost settings-danger"
            disabled={busy}
            aria-label={`Remove folder ${e.name}`}
            onClick={() => void run(() => deployerApi.deleteFolder(server.name, e.name))}
          >
            Remove
          </button>
        </div>
      ))}
      <div className="settings-hint">{ENTRIES_NOTE}</div>
      {!open && (
        <div className="settings-edit-actions">
          <button type="button" className="settings-ghost" onClick={() => start()}>
            Add a folder
          </button>
        </div>
      )}
      {open && (
        <div className="settings-edit deployed-form">
          <label htmlFor={`${pre}-name`}>Folder</label>
          <input
            id={`${pre}-name`}
            aria-label="Folder name"
            value={name}
            disabled={editing}
            spellCheck={false}
            onChange={(e) => setName(e.target.value)}
          />
          <label htmlFor={`${pre}-path`}>Path on the server</label>
          <input
            id={`${pre}-path`}
            aria-label="Folder path"
            value={path}
            placeholder="e.g. /srv/site/content"
            spellCheck={false}
            onChange={(e) => setPath(e.target.value)}
          />
          {error && (
            <div className="sf-error" role="alert">
              {error}
            </div>
          )}
          <div className="settings-edit-actions settings-edit-go">
            <button type="button" disabled={busy || !name.trim() || !path.trim()} onClick={() => void save()}>
              Save folder
            </button>
            <button type="button" className="settings-ghost" disabled={busy} onClick={() => setOpen(false)}>
              Cancel
            </button>
          </div>
        </div>
      )}
      {!open && error && (
        <div className="sf-error" role="alert">
          {error}
        </div>
      )}
    </div>
  )
}

/** A server's Services and Folders lists. */
export function ServerEntries({ server, onChanged }: { server: DeployServer; onChanged: () => void }) {
  return (
    <>
      <ServerServices server={server} onChanged={onChanged} />
      <ServerFolders server={server} onChanged={onChanged} />
    </>
  )
}
