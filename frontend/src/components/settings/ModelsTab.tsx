import { useEffect, useRef, useState } from 'react'
import { api } from '../../api/client'
import { useModels } from '../../store/models'
import type { ModelPrices, PerSecond, SettingsModel, SettingsProvider } from '../../types'
import { DOLLARS_ERR, PriceInput } from './PriceInput'
import { MEDIA_LABELS, NO_PRICES, mediaLines, type Media } from './prices'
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

/** A price field of a model marked free: 0, and not editable. */
const FreeInput = ({ label }: { label: string }) => (
  <span className="settings-price">
    <input type="number" aria-label={label} value={0} disabled readOnly />
  </span>
)

let rateKey = 0
type Rate = { key: number; res: string; price: number | null }
interface MediaDraft {
  per_image: number | null
  per_input_image: number | null
  /** The single per-second price, used while no resolution is listed. */
  flat: number | null
  rates: Rate[]
  bad: Record<string, boolean>
}

/** Per image, per input image and per second; per second is one price, or one per resolution once a resolution is added. */
function MediaEdit({ id, start, onChange, onValidity }: { id: string; start: Media; onChange: (m: Media) => void; onValidity: (bad: boolean) => void }) {
  const [draft, setDraft] = useState<MediaDraft>(() => ({
    per_image: start.per_image,
    per_input_image: start.per_input_image,
    flat: typeof start.per_second === 'number' ? start.per_second : null,
    rates:
      start.per_second && typeof start.per_second === 'object'
        ? Object.entries(start.per_second).map(([res, price]) => ({ key: ++rateKey, res, price }))
        : [],
    bad: {},
  }))
  // A PriceInput reports validity and then its value in one event: each update builds on the last.
  const latest = useRef(draft)

  const push = (patch: (d: MediaDraft) => Partial<MediaDraft>) => {
    const d = { ...latest.current, ...patch(latest.current) }
    latest.current = d
    setDraft(d)
    const labels = d.rates.map((r) => r.res.trim())
    const ratesBad = labels.some((l) => l === '') || new Set(labels).size !== labels.length || d.rates.some((r) => r.price === null)
    const perSecond: PerSecond = d.rates.length ? Object.fromEntries(d.rates.map((r) => [r.res.trim(), r.price as number])) : d.flat
    onChange({ per_image: d.per_image, per_input_image: d.per_input_image, per_second: perSecond })
    onValidity(ratesBad || Object.values(d.bad).some(Boolean))
  }
  const flag = (field: string) => (b: boolean) => push((d) => ({ bad: { ...d.bad, [field]: b } }))
  const setRate = (key: number, patch: Partial<Rate>) => push((d) => ({ rates: d.rates.map((r) => (r.key === key ? { ...r, ...patch } : r)) }))

  return (
    <div className="settings-media-edit">
      {(['per_image', 'per_input_image'] as const).map((field) => (
        <label key={field}>
          {MEDIA_LABELS[field]}{' '}
          <PriceInput
            label={`${id} ${MEDIA_LABELS[field]}`}
            value={draft[field]}
            errText={DOLLARS_ERR}
            onCommit={(v) => push(() => ({ [field]: v }))}
            onValidity={flag(field)}
          />
        </label>
      ))}
      <span className="settings-media-sec">
        {MEDIA_LABELS.per_second}{' '}
        {draft.rates.length === 0 && (
          <PriceInput label={`${id} ${MEDIA_LABELS.per_second}`} value={draft.flat} errText={DOLLARS_ERR} onCommit={(v) => push(() => ({ flat: v }))} onValidity={flag('flat')} />
        )}
        {draft.rates.map((r, i) => (
          <span key={r.key} className="settings-media-rate">
            <input aria-label={`${id} resolution ${i + 1}`} placeholder="e.g. 720p" value={r.res} onChange={(e) => setRate(r.key, { res: e.target.value })} />
            <PriceInput
              label={`${id} per second ${i + 1}`}
              value={r.price}
              errText={DOLLARS_ERR}
              onCommit={(v) => setRate(r.key, { price: v })}
              onValidity={flag(`rate-${r.key}`)}
            />
            <button
              type="button"
              className="settings-ghost"
              aria-label={`Remove resolution ${i + 1} of ${id}`}
              onClick={() =>
                push((d) => {
                  const { [`rate-${r.key}`]: _gone, ...bad } = d.bad
                  return { rates: d.rates.filter((x) => x.key !== r.key), bad }
                })
              }
            >
              ✕
            </button>
          </span>
        ))}
        <button
          type="button"
          className="settings-ghost"
          aria-label={`Add a resolution to ${id}`}
          onClick={() => push((d) => ({ rates: [...d.rates, { key: ++rateKey, res: '', price: null }] }))}
        >
          + resolution
        </button>
      </span>
    </div>
  )
}

/** The media prices of a model marked free: each 0, none editable. */
function FreeMedia({ id }: { id: string }) {
  return (
    <div className="settings-media-edit">
      {(['per_image', 'per_input_image', 'per_second'] as const).map((field) => (
        <label key={field}>
          {MEDIA_LABELS[field]} <FreeInput label={`${id} ${MEDIA_LABELS[field]}`} />
        </label>
      ))}
    </div>
  )
}

/** Four token price inputs, and the media prices in a second row; Save sends them all, null for empty.
 * A hosted model has a Free box: ticked, every price shows 0 and cannot be edited, and Save sends `free: true`. */
function PriceEdit({
  id,
  start,
  startFree = false,
  canBeFree,
  idInput,
  canSave,
  onSave,
  onCancel,
}: {
  id: string
  start: ModelPrices
  startFree?: boolean
  canBeFree: boolean
  idInput?: React.ReactNode
  canSave: boolean
  onSave: (p: ModelPrices & { free?: boolean }) => Promise<boolean>
  onCancel: () => void
}) {
  const [prices, setPrices] = useState<ModelPrices>(startFree ? NO_PRICES : start)
  const [bad, setBad] = useState<Record<string, boolean>>({})
  const [free, setFree] = useState(startFree)
  // Unticking Free starts the inputs afresh, empty: a new key remounts them.
  const [round, setRound] = useState(0)
  const anyBad = !free && Object.values(bad).some(Boolean)
  const toggleFree = () => {
    if (free) {
      setPrices(NO_PRICES)
      setRound((r) => r + 1)
    }
    setBad({})
    setFree(!free)
  }
  return (
    <>
      <tr className="settings-row-sel">
        <td>
          {idInput ?? id}
          {canBeFree && (
            <label className="settings-free">
              <input type="checkbox" aria-label={`${id} Free`} checked={free} onChange={toggleFree} /> Free
            </label>
          )}
        </td>
        {COLS.map(([label, field]) => (
          <td key={field}>
            {free ? (
              <FreeInput label={`${id} ${label}`} />
            ) : (
              <PriceInput
                key={round}
                label={`${id} ${label}`}
                value={prices[field]}
                onCommit={(v) => setPrices((p) => ({ ...p, [field]: v }))}
                onValidity={(b) => setBad((s) => ({ ...s, [field]: b }))}
              />
            )}
          </td>
        ))}
        <td className="settings-rowact">
          <button
            type="button"
            className="settings-pri"
            disabled={!canSave || anyBad}
            // Left out, `free` keeps the model's flag: a model that was free says so when it is unticked.
            onClick={() => void onSave(free ? { ...NO_PRICES, free: true } : startFree ? { ...prices, free: false } : prices)}
          >
            Save
          </button>
          <button type="button" className="settings-ghost" onClick={onCancel}>
            Cancel
          </button>
        </td>
      </tr>
      <tr className="settings-row-sel settings-media">
        <td />
        <td colSpan={5}>
          {free ? (
            <FreeMedia id={id} />
          ) : (
            <MediaEdit
              key={round}
              id={id}
              start={round || startFree ? NO_PRICES : start}
              onChange={(m) => setPrices((p) => ({ ...p, ...m }))}
              onValidity={(b) => setBad((s) => ({ ...s, media: b }))}
            />
          )}
        </td>
      </tr>
    </>
  )
}

const pricesOf = (m: SettingsModel): ModelPrices => ({
  input_per_m: m.input_per_m,
  output_per_m: m.output_per_m,
  cache_write_per_m: m.cache_write_per_m,
  cache_read_per_m: m.cache_read_per_m,
  per_image: m.per_image,
  per_input_image: m.per_input_image,
  per_second: m.per_second,
})


function ModelRow({ m, local }: { m: SettingsModel; local: boolean }) {
  const apply = useModels((s) => s.apply)
  const [editing, setEditing] = useState(false)
  if (editing) {
    return (
      <PriceEdit
        id={m.id}
        start={pricesOf(m)}
        startFree={m.free}
        canBeFree={!local}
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
  const media = mediaLines(m)
  return (
    <>
      <tr>
        <td className="settings-mid">
          {m.id}
          {m.shadows_shared && <div className="settings-hint">replaces the shared entry</div>}
        </td>
        {m.free ? (
          <td className="settings-free" colSpan={4}>
            free
          </td>
        ) : m.priced ? (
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
      {media.length > 0 && (
        <tr className="settings-media" data-testid={`media-${m.id}`}>
          <td />
          <td colSpan={5}>
            {media.map(([label, text]) => (
              <span key={label} className="settings-media-price">
                {label} <b>{text}</b>
              </span>
            ))}
          </td>
        </tr>
      )}
    </>
  )
}

function NewModelRow({ provider, onDone }: { provider: SettingsProvider; onDone: () => void }) {
  const apply = useModels((s) => s.apply)
  const [id, setId] = useState('')
  const mid = id.trim()
  return (
    <PriceEdit
      id={mid || 'new model'}
      start={NO_PRICES}
      canBeFree={!provider.local}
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
                  <ModelRow key={m.id} m={m} local={provider.local} />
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
