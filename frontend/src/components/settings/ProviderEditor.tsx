import { useId, useState } from 'react'
import { api } from '../../api/client'
import { useModels } from '../../store/models'
import type { ModelSource, SettingsProvider } from '../../types'
import { isLocalUrl } from './hosts'

const KINDS = [
  { value: 'openai_compat', label: 'OpenAI-compatible' },
  { value: 'anthropic', label: 'Anthropic' },
] as const

const keyPlaceholder = (key: SettingsProvider['key'] | undefined): string =>
  key === 'saved' ? 'key set (saved here) · paste to replace' : key === 'env' ? 'key set (from .env)' : 'paste the key'

/** Add a provider, or edit one. A pasted key lives only in this component's state until Save. */
export function ProviderEditor({
  provider,
  modelCount,
  onClose,
}: {
  provider?: SettingsProvider
  modelCount: number
  onClose: () => void
}) {
  const apply = useModels((s) => s.apply)
  const id = useId()
  const [name, setName] = useState(provider?.name ?? '')
  const [kind, setKind] = useState<string>(provider?.kind ?? 'openai_compat')
  const [address, setAddress] = useState(provider?.base_url ?? '')
  const [key, setKey] = useState('')
  // null: the owner has not touched the switch, so a new provider follows its address
  const [touched, setTouched] = useState<boolean | null>(null)
  const [busy, setBusy] = useState(false)

  const initialLocal = provider ? provider.source === 'local' : false
  const local = touched !== null ? touched : provider ? initialLocal : isLocalUrl(address)
  const target: ModelSource = local ? 'local' : 'shared'

  const save = async () => {
    const pasted = key
    setKey('') // gone from state whether or not the save succeeds
    setBusy(true)
    try {
      const pname = name.trim()
      let ok = await apply(api.putProvider(pname, { kind, base_url: address.trim() || null, file: provider ? provider.source : target, create: !provider }))
      if (ok && provider && target !== provider.source) ok = await apply(api.moveModels({ provider: pname, id: null, to: target }))
      if (ok && pasted !== '') ok = await apply(api.putProviderKey(pname, pasted))
      if (ok && !provider) onClose()
    } finally {
      setBusy(false)
    }
  }
  const remove = async () => {
    if (!provider) return
    if (modelCount > 0 && !window.confirm(`Delete ${provider.name} and its ${modelCount} ${modelCount === 1 ? 'model' : 'models'}?`)) return
    if (await apply(api.deleteProvider(provider.name))) onClose()
  }
  const removeKey = () => {
    if (provider) void apply(api.deleteProviderKey(provider.name))
  }

  return (
    <div className="settings-edit">
      <label htmlFor={`${id}-name`}>Name</label>
      <input id={`${id}-name`} value={name} readOnly={!!provider} placeholder="e.g. fireworks" onChange={(e) => setName(e.target.value)} />
      <label htmlFor={`${id}-kind`}>Kind</label>
      <select id={`${id}-kind`} value={kind} onChange={(e) => setKind(e.target.value)}>
        {KINDS.map((k) => (
          <option key={k.value} value={k.value}>
            {k.label}
          </option>
        ))}
      </select>
      <label htmlFor={`${id}-addr`}>Address</label>
      <input id={`${id}-addr`} value={address} placeholder="https://…/v1" onChange={(e) => setAddress(e.target.value)} />
      {provider?.api_key_env && (
        <>
          <span className="settings-edit-label">Key variable</span>
          <code>{provider.api_key_env}</code>
        </>
      )}
      <label htmlFor={`${id}-key`}>API key</label>
      <input
        id={`${id}-key`}
        type="password"
        autoComplete="off"
        value={key}
        placeholder={keyPlaceholder(provider?.key)}
        onChange={(e) => setKey(e.target.value)}
      />
      <div className="settings-hint">Write-only: it is stored owner-only on this machine, never in the repo, and never shown again.</div>
      <span className="settings-edit-label">File</span>
      <label className="settings-switch">
        <input
          type="checkbox"
          aria-label="Provider file: this machine only"
          checked={local}
          onChange={(e) => setTouched(e.target.checked)}
        />{' '}
        this machine only
      </label>
      {provider && initialLocal && !local && (
        <div className="settings-hint">Its models stay in this machine's file; move each one with its own switch.</div>
      )}
      {!local && isLocalUrl(address) && <div className="settings-hint settings-warn">This file is committed to a public repo.</div>}
      <span />
      <div className="settings-edit-actions">
        <button type="button" className="settings-pri" disabled={busy || name.trim() === ''} onClick={save}>
          Save provider
        </button>
        <button type="button" onClick={onClose}>
          Cancel
        </button>
        {provider?.key === 'saved' && (
          <button type="button" onClick={removeKey}>
            Remove key
          </button>
        )}
        {provider && (
          <button type="button" className="settings-danger" onClick={remove}>
            Delete provider
          </button>
        )}
      </div>
    </div>
  )
}
