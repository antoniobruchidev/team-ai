import { useId, useState } from 'react'
import { api } from '../../api/client'
import { useServices } from '../../store/services'
import type { LocalServiceEntry, LocalSettingValue, ServiceKeyState } from '../../types'

/** `name=value` per line: integers and decimals (`-5`, `1.5`) become numbers, `true` and `false` booleans.
 * A line without `=`, or a name given twice, throws. */
export function parseSettings(text: string): Record<string, LocalSettingValue> {
  const out: Record<string, LocalSettingValue> = {}
  for (const raw of text.split('\n')) {
    const line = raw.trim()
    if (line === '') continue
    const at = line.indexOf('=')
    if (at < 1) throw new Error(`"${line}" is not name=value`)
    const name = line.slice(0, at).trim()
    const value = line.slice(at + 1).trim()
    if (Object.hasOwn(out, name)) throw new Error(`${name} is given twice`)
    out[name] = /^-?\d+(\.\d+)?$/.test(value) ? Number(value) : value === 'true' ? true : value === 'false' ? false : value
  }
  return out
}

const formatSettings = (s: Record<string, LocalSettingValue>) =>
  Object.entries(s)
    .map(([k, v]) => `${k}=${v}`)
    .join('\n')

function KeyValue({
  label,
  saveLabel,
  state,
  stale,
  onSave,
  onForget,
}: {
  label: string
  saveLabel: string
  state: ServiceKeyState
  /** The typed key name differs from the saved one: a value would go to the wrong name. */
  stale: boolean
  onSave: (value: string) => Promise<unknown>
  onForget: () => Promise<unknown>
}) {
  const id = useId()
  const [value, setValue] = useState('')
  const save = async () => {
    const pasted = value
    setValue('') // gone from state whether or not the save succeeds
    if (pasted !== '') await onSave(pasted)
  }
  return (
    <>
      <label htmlFor={id}>{label}</label>
      <input
        id={id}
        type="password"
        autoComplete="off"
        value={value}
        disabled={stale}
        placeholder={state === 'set' ? 'key set · paste to replace' : 'paste the key'}
        onChange={(e) => setValue(e.target.value)}
      />
      <span />
      {stale && <div className="settings-hint">Save to set this key's value</div>}
      <span />
      <div className="settings-edit-actions">
        <button type="button" disabled={stale || value === ''} onClick={() => void save()}>
          {saveLabel}
        </button>
        <button type="button" disabled={stale || state !== 'set'} onClick={() => void onForget()}>
          Forget
        </button>
      </div>
    </>
  )
}

function LocalEditor({ entry, onClose }: { entry?: LocalServiceEntry; onClose: () => void }) {
  const apply = useServices((s) => s.apply)
  const id = useId()
  const [lid, setLid] = useState(entry?.id ?? '')
  const [title, setTitle] = useState(entry?.title ?? '')
  const [address, setAddress] = useState(entry?.address ?? '')
  const [note, setNote] = useState(entry?.note ?? '')
  const [settings, setSettings] = useState(formatSettings(entry?.settings ?? {}))
  const [testSettings, setTestSettings] = useState(formatSettings(entry?.test_settings ?? {}))
  const [keyName, setKeyName] = useState(entry?.key ?? '')
  const [testKeyName, setTestKeyName] = useState(entry?.test_key ?? '')
  const [open, setOpen] = useState(entry?.tests === 'open')
  const [settingsErr, setSettingsErr] = useState<string | null>(null)
  const [testSettingsErr, setTestSettingsErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const canSave = !busy && lid.trim() !== '' && address.trim() !== ''

  const save = async () => {
    let parsed: Record<string, LocalSettingValue> = {}
    let parsedTest: Record<string, LocalSettingValue> = {}
    setSettingsErr(null)
    setTestSettingsErr(null)
    let bad = false
    try {
      parsed = parseSettings(settings)
    } catch (e) {
      setSettingsErr(e instanceof Error ? e.message : String(e))
      bad = true
    }
    try {
      parsedTest = parseSettings(testSettings)
    } catch (e) {
      setTestSettingsErr(e instanceof Error ? e.message : String(e))
      bad = true
    }
    if (bad) return
    setBusy(true)
    try {
      const ok = await apply(
        api.putLocalService(lid.trim(), {
          title: title.trim(),
          address: address.trim(),
          note: note.trim(),
          settings: parsed,
          key: keyName.trim() || null,
          test_settings: parsedTest,
          test_key: testKeyName.trim() || null,
          tests: open ? 'open' : 'key',
          create: !entry,
        }),
      )
      if (ok) onClose()
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="settings-edit">
      <label htmlFor={`${id}-id`}>Id</label>
      <input id={`${id}-id`} value={lid} readOnly={!!entry} placeholder="e.g. redis" onChange={(e) => setLid(e.target.value)} />
      <label htmlFor={`${id}-title`}>Title</label>
      <input id={`${id}-title`} value={title} onChange={(e) => setTitle(e.target.value)} />
      <label htmlFor={`${id}-address`}>Address</label>
      <input id={`${id}-address`} value={address} placeholder="127.0.0.1:6379" onChange={(e) => setAddress(e.target.value)} />
      <label htmlFor={`${id}-note`}>What it offers</label>
      <textarea id={`${id}-note`} value={note} rows={2} onChange={(e) => setNote(e.target.value)} />
      <label htmlFor={`${id}-settings`}>Settings</label>
      <div>
        <textarea
          id={`${id}-settings`}
          value={settings}
          rows={3}
          placeholder="name=value, one per line"
          onChange={(e) => setSettings(e.target.value)}
        />
        {settingsErr && (
          <div className="settings-err" role="alert">
            {settingsErr}
          </div>
        )}
      </div>
      <label htmlFor={`${id}-tsettings`}>Test settings</label>
      <div>
        <textarea
          id={`${id}-tsettings`}
          value={testSettings}
          rows={3}
          placeholder="name=value, one per line"
          onChange={(e) => setTestSettings(e.target.value)}
        />
        {testSettingsErr && (
          <div className="settings-err" role="alert">
            {testSettingsErr}
          </div>
        )}
      </div>
      <label htmlFor={`${id}-keyname`}>Key name</label>
      <input id={`${id}-keyname`} value={keyName} placeholder="e.g. REDIS_PASSWORD" onChange={(e) => setKeyName(e.target.value)} />
      {entry && (entry.key || keyName.trim()) && (
        <KeyValue
          label="Key value"
          saveLabel="Save key"
          stale={keyName.trim() !== (entry.key ?? '')}
          state={entry.key_state}
          onSave={(v) => apply(api.putLocalKey(entry.id, v))}
          onForget={() => apply(api.deleteLocalKey(entry.id))}
        />
      )}
      <label htmlFor={`${id}-tkeyname`}>Test key name</label>
      <input
        id={`${id}-tkeyname`}
        value={testKeyName}
        placeholder="e.g. REDIS_TEST_PASSWORD"
        onChange={(e) => setTestKeyName(e.target.value)}
      />
      {entry && (entry.test_key || testKeyName.trim()) && (
        <KeyValue
          label="Test key value"
          saveLabel="Save test key"
          stale={testKeyName.trim() !== (entry.test_key ?? '')}
          state={entry.test_key_state}
          onSave={(v) => apply(api.putLocalTestKey(entry.id, v))}
          onForget={() => apply(api.deleteLocalTestKey(entry.id))}
        />
      )}
      <span />
      <label className="settings-switch">
        <input type="checkbox" checked={open} onChange={(e) => setOpen(e.target.checked)} /> Nothing to protect: tests need no key
      </label>
      {entry && <div className="settings-hint" style={{ gridColumn: '1 / -1' }}>Key values are write-only: stored owner-only on this machine and never shown again.</div>}
      <span />
      <div className="settings-edit-actions">
        <button type="button" className="settings-pri" disabled={!canSave} onClick={() => void save()}>
          Save local service
        </button>
        <button type="button" onClick={onClose}>
          Cancel
        </button>
      </div>
    </div>
  )
}

function DeleteAsk({ entry, onDone }: { entry: LocalServiceEntry; onDone: () => void }) {
  const apply = useServices((s) => s.apply)
  const [forget, setForget] = useState(false)
  const hasKeys = !!(entry.key || entry.test_key)
  return (
    <div className="settings-hint">
      Delete {entry.title || entry.id}?{' '}
      {hasKeys && (
        <label>
          <input type="checkbox" checked={forget} onChange={(e) => setForget(e.target.checked)} /> also forget its key values
        </label>
      )}{' '}
      <button
        type="button"
        onClick={() =>
          void apply(api.deleteLocalService(entry.id, forget)).then((ok) => {
            if (ok) onDone()
          })
        }
      >
        Delete
      </button>
      <button type="button" onClick={onDone}>
        Cancel
      </button>
    </div>
  )
}

function LocalRow({ entry }: { entry: LocalServiceEntry }) {
  const [editing, setEditing] = useState(false)
  const [deleting, setDeleting] = useState(false)
  if (editing) return <LocalEditor entry={entry} onClose={() => setEditing(false)} />
  return (
    <div data-testid={`local-${entry.id}`} className="settings-row">
      <div>
        <strong>{entry.title || entry.id}</strong> <span className="settings-hint">{`${entry.address} (${entry.where})`}</span>
      </div>
      {entry.note && <div>{entry.note}</div>}
      {entry.test_problem ? (
        <div className="settings-err">{`Tests: ${entry.test_problem}`}</div>
      ) : (
        <div className="settings-hint">Tests: ready</div>
      )}
      {entry.run_problem && <div className="settings-err">{entry.run_problem}</div>}
      <div className="settings-edit-actions">
        <button type="button" aria-label={`Edit ${entry.id}`} onClick={() => setEditing(true)}>
          Edit
        </button>
        <button type="button" aria-label={`Delete ${entry.id}`} onClick={() => setDeleting(true)} disabled={deleting}>
          Delete
        </button>
      </div>
      {deleting && <DeleteAsk entry={entry} onDone={() => setDeleting(false)} />}
    </div>
  )
}

/** Services on this machine or its network that nodes may reach by their exact host:port. */
export function LocalServicesSection() {
  const entries = useServices((s) => s.data?.local_services) ?? []
  const [adding, setAdding] = useState(false)
  return (
    <section className="settings-prov" aria-label="Local services">
      <div className="settings-prov-h">
        <span className="settings-prov-name">Local services</span>
        <button type="button" onClick={() => setAdding(true)} disabled={adding}>
          + Local service
        </button>
      </div>
      <div className="settings-prov-b">
        {adding && <LocalEditor onClose={() => setAdding(false)} />}
        {entries.map((e) => (
          <LocalRow key={e.id} entry={e} />
        ))}
        {entries.length === 0 && !adding && <div className="settings-hint">None yet.</div>}
      </div>
    </section>
  )
}
