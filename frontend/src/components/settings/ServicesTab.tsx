import { useEffect, useId, useState } from 'react'
import { api } from '../../api/client'
import { useServices } from '../../store/services'
import type { ModelSource, ProviderEntry, ProviderKind, ServiceEntry } from '../../types'
import { LocalServicesSection } from './LocalServicesSection'
import { DOLLARS_ERR, PriceInput } from './PriceInput'
import { SERVICE_KEY_CHIP } from './prices'

const money = (v: number | null) =>
  v === null
    ? '—'
    : v.toLocaleString('en-US', {
        minimumFractionDigits: 2,
        maximumFractionDigits: 6,
      })
const chargeText = (s: ServiceEntry) =>
  s.gpu ? `${s.gpu.count}× ${s.gpu.type}, per hour` : s.charge === 'hour' ? 'per hour' : `per ${s.per} ${s.unit ?? 'unit'}`
const KIND_TEXT: Record<ProviderKind, string> = {
  plain: 'plain',
  runpod: 'RunPod',
}
const isDrift = (m: string) => m.includes('changed on disk')

/** Add a service, or edit one. A pasted key lives only in this component's state until Save key. */
function ServiceEditor({ service, provider: preset, onClose }: { service?: ServiceEntry; provider?: string; onClose: () => void }) {
  const apply = useServices((s) => s.apply)
  const providers = useServices((s) => s.data?.providers ?? [])
  const id = useId()
  const [sid, setSid] = useState(service?.id ?? '')
  const [title, setTitle] = useState(service?.title ?? '')
  const [charge, setCharge] = useState<'hour' | 'unit'>(service?.charge ?? 'hour')
  const [unit, setUnit] = useState(service?.unit ?? '')
  const [per, setPer] = useState(String(service?.per ?? 1))
  const [price, setPrice] = useState<number | null>(service?.price ?? null)
  const [priceBad, setPriceBad] = useState(false)
  const [keyName, setKeyName] = useState(service?.key ?? '')
  const [providerId, setProviderId] = useState(service?.provider ?? preset ?? '')
  const [gpuType, setGpuType] = useState(service?.gpu?.type ?? '')
  const [gpuCount, setGpuCount] = useState(String(service?.gpu?.count ?? 1))
  const [sites, setSites] = useState((service?.sites ?? []).join('\n'))
  const [local, setLocal] = useState(service ? service.source === 'local' : true)
  const [key, setKey] = useState('')
  const [busy, setBusy] = useState(false)

  const under = providers.find((p) => p.id === providerId)
  const runpod = under?.kind === 'runpod'
  const perN = Number(per)
  const perOk = charge === 'hour' || (Number.isInteger(perN) && perN >= 1)
  const countN = Number(gpuCount)
  const gpuOk = !runpod || (gpuType.trim() !== '' && Number.isInteger(countN) && countN >= 1)
  const canSave = !busy && !priceBad && perOk && gpuOk && sid.trim() !== '' && (runpod || charge === 'hour' || unit.trim() !== '')

  const save = async () => {
    setBusy(true)
    try {
      const file: ModelSource = local ? 'local' : 'shared'
      let ok = await apply(
        api.putService(sid.trim(), {
          title: title.trim(),
          charge: runpod ? 'hour' : charge,
          unit: !runpod && charge === 'unit' ? unit.trim() : null,
          per: !runpod && charge === 'unit' ? perN : 1,
          price,
          key: under ? null : keyName.trim() || null,
          provider: under ? under.id : null,
          gpu: runpod ? { type: gpuType.trim(), count: countN } : null,
          sites: sites.split('\n').map((x) => x.trim()).filter(Boolean),
          file: service ? service.source : file,
          create: !service,
        }),
      )
      if (ok && service && file !== service.source) ok = await apply(api.moveService(service.id, file))
      if (ok) onClose()
    } finally {
      setBusy(false)
    }
  }
  const saveKey = async () => {
    if (!service) return
    const pasted = key
    setKey('') // gone from state whether or not the save succeeds
    if (pasted !== '') await apply(api.putServiceKey(service.id, pasted))
  }

  return (
    <div className="settings-edit">
      <label htmlFor={`${id}-id`}>Id</label>
      <input id={`${id}-id`} value={sid} readOnly={!!service} placeholder="e.g. speech" onChange={(e) => setSid(e.target.value)} />
      <label htmlFor={`${id}-title`}>Title</label>
      <input id={`${id}-title`} value={title} onChange={(e) => setTitle(e.target.value)} />
      <label htmlFor={`${id}-provider`}>Provider</label>
      <select id={`${id}-provider`} value={providerId} onChange={(e) => setProviderId(e.target.value)}>
        <option value="">No provider</option>
        {providers.map((p) => (
          <option key={p.id} value={p.id}>
            {p.title || p.id}
          </option>
        ))}
      </select>
      {runpod ? (
        <>
          <label htmlFor={`${id}-gpu`}>GPU type</label>
          <input id={`${id}-gpu`} value={gpuType} placeholder="e.g. NVIDIA GeForce RTX 4090" onChange={(e) => setGpuType(e.target.value)} />
          <label htmlFor={`${id}-gpus`}>GPU count</label>
          <input
            id={`${id}-gpus`}
            type="number"
            min={1}
            step={1}
            value={gpuCount}
            aria-invalid={!gpuOk || undefined}
            onChange={(e) => setGpuCount(e.target.value)}
          />
        </>
      ) : (
        <>
          <label htmlFor={`${id}-charge`}>Charge</label>
          <select id={`${id}-charge`} value={charge} onChange={(e) => setCharge(e.target.value as 'hour' | 'unit')}>
            <option value="hour">per hour</option>
            <option value="unit">per unit</option>
          </select>
        </>
      )}
      {!runpod && charge === 'unit' && (
        <>
          <label htmlFor={`${id}-unit`}>Unit</label>
          <input id={`${id}-unit`} value={unit} placeholder="e.g. characters" onChange={(e) => setUnit(e.target.value)} />
          <label htmlFor={`${id}-per`}>Per</label>
          <input
            id={`${id}-per`}
            type="number"
            min={1}
            step={1}
            value={per}
            aria-invalid={!perOk || undefined}
            onChange={(e) => setPer(e.target.value)}
          />
        </>
      )}
      <span className="settings-edit-label">Price</span>
      <PriceInput label="Price" value={price} errText={DOLLARS_ERR} onCommit={setPrice} onValidity={setPriceBad} />
      <label htmlFor={`${id}-sites`}>Sites</label>
      <textarea id={`${id}-sites`} rows={3} value={sites} placeholder="one per line, e.g. huggingface.co or *.proxy.runpod.net" onChange={(e) => setSites(e.target.value)} />
      {!under && (
        <>
          <label htmlFor={`${id}-keyname`}>Key name</label>
          <input id={`${id}-keyname`} value={keyName} placeholder="e.g. SPEECH_API_KEY" onChange={(e) => setKeyName(e.target.value)} />
        </>
      )}
      <span className="settings-edit-label">File</span>
      <label className="settings-switch">
        <input type="checkbox" aria-label="Service file: this machine only" checked={local} onChange={(e) => setLocal(e.target.checked)} />{' '}
        this machine only
      </label>
      {!local && <div className="settings-hint settings-warn">This file is committed to a public repo.</div>}
      {!under && service?.key && (
        <>
          <label htmlFor={`${id}-key`}>Key value</label>
          <input
            id={`${id}-key`}
            type="password"
            autoComplete="off"
            value={key}
            placeholder={service.key_state === 'set' ? 'key set · paste to replace' : 'paste the key'}
            onChange={(e) => setKey(e.target.value)}
          />
          <div className="settings-hint">
            Write-only: it is stored owner-only on this machine, never in the repo, and never shown again.
          </div>
          <span />
          <div className="settings-edit-actions">
            <button type="button" disabled={key === ''} onClick={() => void saveKey()}>
              Save key
            </button>
            <button type="button" disabled={service.key_state !== 'set'} onClick={() => void apply(api.deleteServiceKey(service.id))}>
              Forget
            </button>
          </div>
        </>
      )}
      <span />
      <div className="settings-edit-actions">
        <button type="button" className="settings-pri" disabled={!canSave} onClick={() => void save()}>
          Save service
        </button>
        <button type="button" onClick={onClose}>
          Cancel
        </button>
      </div>
    </div>
  )
}

/** Add a provider, or edit one: the one key its services share. A pasted key lives only in this component's state until Save key. */
function ProviderEditor({ provider, onClose }: { provider?: ProviderEntry; onClose: () => void }) {
  const apply = useServices((s) => s.apply)
  const id = useId()
  const [pid, setPid] = useState(provider?.id ?? '')
  const [title, setTitle] = useState(provider?.title ?? '')
  const [kind, setKind] = useState<ProviderKind>(provider?.kind ?? 'plain')
  const [keyName, setKeyName] = useState(provider?.key ?? '')
  const [local, setLocal] = useState(provider ? provider.source === 'local' : true)
  const [key, setKey] = useState('')
  const [busy, setBusy] = useState(false)
  const canSave = !busy && pid.trim() !== ''

  const save = async () => {
    setBusy(true)
    try {
      const file: ModelSource = local ? 'local' : 'shared'
      let ok = await apply(
        api.putServiceProvider(pid.trim(), {
          title: title.trim(),
          kind,
          key: keyName.trim() || null,
          file: provider ? provider.source : file,
          create: !provider,
        }),
      )
      if (ok && provider && file !== provider.source) ok = await apply(api.moveServiceProvider(provider.id, file))
      if (ok) onClose()
    } finally {
      setBusy(false)
    }
  }
  const saveKey = async () => {
    if (!provider) return
    const pasted = key
    setKey('') // gone from state whether or not the save succeeds
    if (pasted !== '') await apply(api.putServiceProviderKey(provider.id, pasted))
  }

  return (
    <div className="settings-edit">
      <label htmlFor={`${id}-id`}>Id</label>
      <input id={`${id}-id`} value={pid} readOnly={!!provider} placeholder="e.g. runpod" onChange={(e) => setPid(e.target.value)} />
      <label htmlFor={`${id}-title`}>Title</label>
      <input id={`${id}-title`} value={title} onChange={(e) => setTitle(e.target.value)} />
      <label htmlFor={`${id}-kind`}>Kind</label>
      <select id={`${id}-kind`} value={kind} onChange={(e) => setKind(e.target.value as ProviderKind)}>
        <option value="plain">plain</option>
        <option value="runpod">RunPod</option>
      </select>
      <label htmlFor={`${id}-keyname`}>Key name</label>
      <input id={`${id}-keyname`} value={keyName} placeholder="e.g. RUNPOD_API_KEY" onChange={(e) => setKeyName(e.target.value)} />
      <span className="settings-edit-label">File</span>
      <label className="settings-switch">
        <input type="checkbox" aria-label="Provider file: this machine only" checked={local} onChange={(e) => setLocal(e.target.checked)} />{' '}
        this machine only
      </label>
      {!local && <div className="settings-hint settings-warn">This file is committed to a public repo.</div>}
      {provider?.key && (
        <>
          <label htmlFor={`${id}-key`}>Key value</label>
          <input
            id={`${id}-key`}
            type="password"
            autoComplete="off"
            value={key}
            placeholder={provider.key_state === 'set' ? 'key set · paste to replace' : 'paste the key'}
            onChange={(e) => setKey(e.target.value)}
          />
          <div className="settings-hint">
            Write-only: it is stored owner-only on this machine, never in the repo, and never shown again.
          </div>
          <span />
          <div className="settings-edit-actions">
            <button type="button" disabled={key === ''} onClick={() => void saveKey()}>
              Save key
            </button>
            <button
              type="button"
              disabled={provider.key_state !== 'set'}
              onClick={() => void apply(api.deleteServiceProviderKey(provider.id))}
            >
              Forget
            </button>
          </div>
        </>
      )}
      <span />
      <div className="settings-edit-actions">
        <button type="button" className="settings-pri" disabled={!canSave} onClick={() => void save()}>
          Save provider
        </button>
        <button type="button" onClick={onClose}>
          Cancel
        </button>
      </div>
    </div>
  )
}

function DeleteAsk({ service, provider, onDone }: { service?: ServiceEntry; provider?: ProviderEntry; onDone: () => void }) {
  const apply = useServices((s) => s.apply)
  const target = (provider ?? service) as ProviderEntry | ServiceEntry
  const [forget, setForget] = useState(false)
  return (
    <div className="settings-err" role="group" aria-label={`Delete ${target.id}?`}>
      <span>Delete {target.title || target.id}?</span>
      {target.key && (
        <label className="settings-switch">
          <input type="checkbox" checked={forget} onChange={(e) => setForget(e.target.checked)} aria-label="forget its key too" /> forget
          its key too
        </label>
      )}
      <button
        type="button"
        className="settings-danger"
        onClick={async () => {
          await apply(provider ? api.deleteServiceProvider(provider.id, forget) : api.deleteService(target.id, forget))
          onDone()
        }}
      >
        Confirm delete
      </button>
      <button type="button" onClick={onDone}>
        Cancel
      </button>
    </div>
  )
}

function ServiceRow({ s }: { s: ServiceEntry }) {
  const [editing, setEditing] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const chip = s.provider ? { text: 'provider key', cls: '' } : SERVICE_KEY_CHIP[s.key_state]
  return (
    <>
      <tr data-testid={`service-${s.id}`}>
        <td>{s.title}</td>
        <td className="settings-mid">{s.id}</td>
        <td>{chargeText(s)}</td>
        <td>{money(s.price)}</td>
        <td>
          <span className={`settings-chip ${s.source === 'local' ? 'settings-badge' : ''}`}>
            {s.source === 'local' ? 'this machine' : 'shared'}
          </span>
        </td>
        <td>
          <span className={`settings-chip ${chip.cls}`}>{chip.text}</span>
        </td>
        <td className="settings-rowact">
          <button type="button" className="settings-ghost" aria-label={`Edit ${s.id}`} onClick={() => setEditing(!editing)}>
            Edit
          </button>
          <button type="button" className="settings-ghost settings-danger" aria-label={`Delete ${s.id}`} onClick={() => setDeleting(true)}>
            ✕
          </button>
        </td>
      </tr>
      {(editing || deleting) && (
        <tr>
          <td colSpan={7}>
            {editing && <ServiceEditor service={s} onClose={() => setEditing(false)} />}
            {deleting && <DeleteAsk service={s} onDone={() => setDeleting(false)} />}
          </td>
        </tr>
      )}
    </>
  )
}

function ServiceTable({ services }: { services: ServiceEntry[] }) {
  return (
    <table className="settings-table">
      <thead>
        <tr>
          <th>Title</th>
          <th>Id</th>
          <th>Charge</th>
          <th>Price (USD)</th>
          <th>File</th>
          <th>Key</th>
          <th />
        </tr>
      </thead>
      <tbody>
        {services.map((s) => (
          <ServiceRow key={s.id} s={s} />
        ))}
      </tbody>
    </table>
  )
}

/** One provider with its services, or (no `provider`) the services that have none. */
function ProviderGroup({ provider, services }: { provider?: ProviderEntry; services: ServiceEntry[] }) {
  const [editing, setEditing] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [adding, setAdding] = useState(false)
  if (!provider && !services.length) return null
  const chip = provider ? SERVICE_KEY_CHIP[provider.key_state] : null
  return (
    <section className="settings-prov" data-testid={`provider-${provider?.id ?? 'none'}`}>
      <div className="settings-prov-h">
        <span className="settings-prov-name">{provider ? provider.title || provider.id : 'No provider'}</span>
        {provider && (
          <>
            <span className="settings-chip">{KIND_TEXT[provider.kind]}</span>
            <span className={`settings-chip ${provider.source === 'local' ? 'settings-badge' : ''}`}>
              {provider.source === 'local' ? 'this machine' : 'shared'}
            </span>
            {chip && <span className={`settings-chip ${chip.cls}`}>{chip.text}</span>}
            <button type="button" className="settings-ghost" onClick={() => setAdding(true)} disabled={adding}>
              + Service here
            </button>
            <button
              type="button"
              className="settings-ghost"
              aria-label={`Edit provider ${provider.id}`}
              onClick={() => setEditing(!editing)}
            >
              Edit
            </button>
            <button
              type="button"
              className="settings-ghost settings-danger"
              aria-label={`Delete provider ${provider.id}`}
              onClick={() => setDeleting(true)}
            >
              ✕
            </button>
          </>
        )}
      </div>
      <div className="settings-prov-b">
        {provider && editing && <ProviderEditor provider={provider} onClose={() => setEditing(false)} />}
        {provider && deleting && <DeleteAsk provider={provider} onDone={() => setDeleting(false)} />}
        {provider && adding && <ServiceEditor provider={provider.id} onClose={() => setAdding(false)} />}
        {services.length > 0 && <ServiceTable services={services} />}
      </div>
    </section>
  )
}

export function ServicesTab() {
  const data = useServices((s) => s.data)
  const error = useServices((s) => s.error)
  const apply = useServices((s) => s.apply)
  const load = useServices((s) => s.load)
  const [adding, setAdding] = useState(false)
  const [addingProvider, setAddingProvider] = useState(false)

  useEffect(() => {
    void load()
  }, [load])

  const reload = () => void apply(api.reloadServices())
  return (
    <div className="settings-panel">
      <div className="settings-toolbar">
        <button type="button" onClick={() => setAdding(true)} disabled={adding}>
          + Service
        </button>
        <button type="button" onClick={() => setAddingProvider(true)} disabled={addingProvider}>
          + Provider
        </button>
      </div>
      {error && (
        <div className="settings-err" role="alert">
          {error}
          {isDrift(error) ? (
            <button type="button" onClick={reload}>
              Reload
            </button>
          ) : (
            !data && (
              <button type="button" onClick={() => void load()}>
                Retry
              </button>
            )
          )}
        </div>
      )}
      {data?.errors.map((e) => (
        <div className="settings-err" key={e}>
          {e}{' '}
          <button type="button" onClick={reload}>
            Reload
          </button>
        </div>
      ))}
      {adding && (
        <section className="settings-prov">
          <div className="settings-prov-h">
            <span className="settings-prov-name">New service</span>
          </div>
          <div className="settings-prov-b">
            <ServiceEditor onClose={() => setAdding(false)} />
          </div>
        </section>
      )}
      {addingProvider && (
        <section className="settings-prov">
          <div className="settings-prov-h">
            <span className="settings-prov-name">New provider</span>
          </div>
          <div className="settings-prov-b">
            <ProviderEditor onClose={() => setAddingProvider(false)} />
          </div>
        </section>
      )}
      {data && (
        <div className="settings-scroll">
          {data.providers.map((p) => (
            <ProviderGroup key={p.id} provider={p} services={data.services.filter((s) => s.provider === p.id)} />
          ))}
          <ProviderGroup services={data.services.filter((s) => !s.provider || !data.providers.some((p) => p.id === s.provider))} />
        </div>
      )}
      <LocalServicesSection />
      <div className="settings-hint">USD per hour, or per the unit shown.</div>
    </div>
  )
}
