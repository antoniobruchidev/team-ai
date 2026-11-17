import { useEffect, useState } from 'react'
import { api } from '../../api/client'
import { useModels } from '../../store/models'
import type { ModelPrices, SettingsModel, SettingsProvider } from '../../types'
import { PriceInput } from './PriceInput'
import { ProviderEditor } from './ProviderEditor'

export const KEY_CHIP: Record<SettingsProvider['key'], { text: string; cls: string }> = {
  saved: { text: 'key saved here', cls: 'settings-chip-ok' },
  env: { text: 'key from .env', cls: 'settings-chip-ok' },
  none: { text: 'no key', cls: 'settings-chip-err' },
  not_needed: { text: 'no key needed', cls: '' },
}
const COLS = [
  ['Input', 'input_per_m'],
  ['Cache write', 'cache_write_per_m'],
  ['Cache read', 'cache_read_per_m'],
  ['Output', 'output_per_m'],
] as const

const money = (v: number | null) => (v === null ? '—' : v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 6 }))
const isDrift = (m: string) => m.includes('changed on disk')

/** Four price inputs; Save sends them all, null for empty. */
function PriceEdit({
  id,
  start,
  idInput,
  canSave,
  onSave,
  onCancel,
}: {
  id: string
  start: ModelPrices
  idInput?: React.ReactNode
  canSave: boolean
  onSave: (p: ModelPrices) => Promise<boolean>
  onCancel: () => void
}) {
  const [prices, setPrices] = useState<ModelPrices>(start)
  const [bad, setBad] = useState<Record<string, boolean>>({})
  const anyBad = Object.values(bad).some(Boolean)
  return (
    <tr className="settings-row-sel">
      <td>{idInput ?? id}</td>
      {COLS.map(([label, field]) => (
        <td key={field}>
          <PriceInput
            label={`${id} ${label}`}
            value={prices[field]}
            onCommit={(v) => setPrices((p) => ({ ...p, [field]: v }))}
            onValidity={(b) => setBad((s) => ({ ...s, [field]: b }))}
          />
        </td>
      ))}
      <td className="settings-rowact">
        <button type="button" className="settings-pri" disabled={!canSave || anyBad} onClick={() => void onSave(prices)}>
          Save
        </button>
        <button type="button" className="settings-ghost" onClick={onCancel}>
          Cancel
        </button>
      </td>
    </tr>
  )
}

const pricesOf = (m: SettingsModel): ModelPrices => ({
  input_per_m: m.input_per_m,
  output_per_m: m.output_per_m,
  cache_write_per_m: m.cache_write_per_m,
  cache_read_per_m: m.cache_read_per_m,
})

function ModelRow({ m }: { m: SettingsModel }) {
  const apply = useModels((s) => s.apply)
  const [editing, setEditing] = useState(false)
  if (editing) {
    return (
      <PriceEdit
        id={m.id}
        start={pricesOf(m)}
        canSave
        onCancel={() => setEditing(false)}
        onSave={async (p) => {
          const ok = await apply(api.putModel(m.provider, m.id, { ...p, file: m.source }))
          if (ok) setEditing(false)
          return ok
        }}
      />
    )
  }
  return (
    <tr>
      <td className="settings-mid">
        {m.id}
        {m.shadows_shared && <div className="settings-hint">replaces the shared entry</div>}
      </td>
      {m.priced ? (
        COLS.map(([, field]) => <td key={field}>{money(m[field])}</td>)
      ) : (
        <td className="settings-none" colSpan={4}>
          no price — a capped Start is refused
        </td>
      )}
      <td className="settings-rowact">
        {m.priced ? (
          <button type="button" className="settings-ghost" aria-label={`Edit ${m.id}`} onClick={() => setEditing(true)}>
            Edit
          </button>
        ) : (
          <button type="button" onClick={() => setEditing(true)}>
            Add price
          </button>
        )}
        <button type="button" className="settings-ghost settings-danger" aria-label={`Delete ${m.id}`} onClick={() => void apply(api.deleteModel(m.provider, m.id))}>
          ✕
        </button>
        <label className="settings-switch">
          <input
            type="checkbox"
            aria-label={`${m.id}: this machine only`}
            checked={m.source === 'local'}
            onChange={() => void apply(api.moveModels({ provider: m.provider, id: m.id, to: m.source === 'local' ? 'shared' : 'local' }))}
          />{' '}
          this machine only
        </label>
      </td>
    </tr>
  )
}

function NewModelRow({ provider, onDone }: { provider: SettingsProvider; onDone: () => void }) {
  const apply = useModels((s) => s.apply)
  const [id, setId] = useState('')
  const mid = id.trim()
  return (
    <PriceEdit
      id={mid || 'new model'}
      start={{ input_per_m: null, output_per_m: null, cache_write_per_m: null, cache_read_per_m: null }}
      canSave={mid !== ''}
      idInput={<input aria-label="New model id" value={id} placeholder="model id" onChange={(e) => setId(e.target.value)} />}
      onCancel={onDone}
      onSave={async (p) => {
        const ok = await apply(api.putModel(provider.name, mid, { ...p, file: provider.source, create: true }))
        if (ok) onDone()
        return ok
      }}
    />
  )
}

function ProviderGroup({ provider, models, count }: { provider: SettingsProvider; models: SettingsModel[]; count: number }) {
  const [open, setOpen] = useState(true)
  const [editing, setEditing] = useState(false)
  const [adding, setAdding] = useState(false)
  const unpriced = models.filter((m) => !m.priced).length
  const chip = KEY_CHIP[provider.key]
  return (
    <section className="settings-prov" data-testid={`provider-${provider.name}`}>
      <div className="settings-prov-h">
        <button type="button" className="settings-ghost" aria-expanded={open} aria-label={`${open ? 'Collapse' : 'Expand'} ${provider.name}`} onClick={() => setOpen(!open)}>
          {open ? '▾' : '▸'}
        </button>
        <span className="settings-prov-name">{provider.name}</span>
        <span className="settings-prov-url">{provider.base_url}</span>
        <span className={`settings-chip ${chip.cls}`}>{chip.text}</span>
        {unpriced > 0 && <span className="settings-chip settings-chip-warn">{unpriced} without price</span>}
        {provider.source === 'local' && <span className="settings-chip settings-badge">this machine only</span>}
        <button type="button" className="settings-ghost" aria-label={`Edit provider ${provider.name}`} onClick={() => setEditing(!editing)}>
          Edit
        </button>
      </div>
      {open && (
        <div className="settings-prov-b">
          {editing && <ProviderEditor provider={provider} modelCount={count} onClose={() => setEditing(false)} />}
          <div className="settings-scroll">
            <table className="settings-table">
              <thead>
                <tr>
                  <th>Model id</th>
                  {COLS.map(([label]) => (
                    <th key={label}>{label}</th>
                  ))}
                  <th />
                </tr>
              </thead>
              <tbody>
                {models.map((m) => (
                  <ModelRow key={m.id} m={m} />
                ))}
                {adding && <NewModelRow provider={provider} onDone={() => setAdding(false)} />}
              </tbody>
            </table>
          </div>
          <div className="settings-foot">
            <button type="button" onClick={() => setAdding(true)} disabled={adding}>
              + Model
            </button>
          </div>
        </div>
      )}
    </section>
  )
}

export function ModelsTab() {
  const data = useModels((s) => s.data)
  const error = useModels((s) => s.error)
  const apply = useModels((s) => s.apply)
  const load = useModels((s) => s.load)
  const [filter, setFilter] = useState('')
  const [adding, setAdding] = useState(false)

  useEffect(() => {
    void load()
  }, [load])

  const reload = () => void apply(api.reloadModels())
  const q = filter.trim().toLowerCase()
  const groups = (data?.providers ?? []).flatMap((p) => {
    const all = data!.models.filter((m) => m.provider === p.name)
    // delete_provider removes only the models in the provider's own file
    const count = all.filter((m) => m.source === p.source).length
    if (!q || p.name.toLowerCase().includes(q)) return [{ p, shown: all, count }]
    const shown = all.filter((m) => m.id.toLowerCase().includes(q))
    return shown.length ? [{ p, shown, count }] : []
  })

  return (
    <div className="settings-panel">
      <div className="settings-toolbar">
        <input placeholder="Filter models…" aria-label="Filter models" value={filter} onChange={(e) => setFilter(e.target.value)} />
        <button type="button" onClick={() => setAdding(true)} disabled={adding}>
          + Provider
        </button>
      </div>
      {error && (
        <div className="settings-err" role="alert">
          {error}
          {isDrift(error) && (
            <button type="button" onClick={reload}>
              Reload
            </button>
          )}
        </div>
      )}
      {data && (
        <>
          {data.errors.shared && (
            <div className="settings-err">
              config/models.yaml: {data.errors.shared}{' '}
              <button type="button" onClick={reload}>
                Reload
              </button>
            </div>
          )}
          {data.errors.local && (
            <div className="settings-err">
              config/local-models.yaml: {data.errors.local}{' '}
              <button type="button" onClick={reload}>
                Reload
              </button>
            </div>
          )}
        </>
      )}
      {adding && (
        <section className="settings-prov">
          <div className="settings-prov-h">
            <span className="settings-prov-name">New provider</span>
          </div>
          <div className="settings-prov-b">
            <ProviderEditor modelCount={0} onClose={() => setAdding(false)} />
          </div>
        </section>
      )}
      {groups.map(({ p, shown, count }) => (
        <ProviderGroup key={p.name} provider={p} models={shown} count={count} />
      ))}
      <div className="settings-hint">USD per 1M tokens. A running Operator keeps its prices until its next Start.</div>
    </div>
  )
}
