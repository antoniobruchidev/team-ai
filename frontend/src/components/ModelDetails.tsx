import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { api } from '../api/client'
import { useModels } from '../store/models'
import type { ModelPrices } from '../types'
import { PriceInput } from './settings/PriceInput'
import { SettingsWindow } from './settings/SettingsWindow'
import { KEY_CHIP } from './settings/ModelsTab'
import { mediaLines } from './settings/prices'

export const NOT_IN_CATALOG_NOTE = 'Not in Settings → Models: its cost is counted as $0.'
export const FREE_TEXT = 'Free'
export const NO_PRICE_NOTE = 'No price for this model. With a cap set, Start is refused until it has one.'

const COLS = [
  ['Input', 'input_per_m'],
  ['Cache write', 'cache_write_per_m'],
  ['Cache read', 'cache_read_per_m'],
  ['Output', 'output_per_m'],
] as const

const money = (v: number | null) =>
  v === null ? '—' : v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 6 })

/** What a chosen model costs and whether its provider has a key, right under the field; prices are editable here. */
export function ModelDetails({ provider, model, locked }: { provider: string; model: string; locked: boolean }) {
  const data = useModels((s) => s.data)
  const apply = useModels((s) => s.apply)
  const error = useModels((s) => s.error)
  const [editing, setEditing] = useState(false)
  const [prices, setPrices] = useState<ModelPrices | null>(null)
  const [bad, setBad] = useState<Record<string, boolean>>({})
  const [settingsOpen, setSettingsOpen] = useState(false)

  useEffect(() => {
    if (!useModels.getState().data) void useModels.getState().load()
  }, [])

  const load = useModels((s) => s.load)
  const m = data?.models.find((x) => x.provider === provider && x.id === model)
  const p = data?.providers.find((x) => x.name === provider)
  if (!data && error) {
    return (
      <div className="model-details model-details-warn nodrag nowheel">
        <span>{error}</span>
        <button type="button" onClick={() => void load()}>
          Retry
        </button>
      </div>
    )
  }
  if (!data || !p) return null
  const openSettings = () => setSettingsOpen(true)
  const settingsWindow =
    settingsOpen && createPortal(<SettingsWindow initialTab="models" onClose={() => setSettingsOpen(false)} />, document.body)
  if (!m) {
    return (
      <div className="model-details nodrag nowheel" onKeyDown={(e) => e.stopPropagation()} onKeyUp={(e) => e.stopPropagation()}>
        <div className="model-details-warn" role="alert">{NOT_IN_CATALOG_NOTE}</div>
        <button type="button" className="settings-ghost" onClick={openSettings}>
          open in Settings
        </button>
        {settingsWindow}
      </div>
    )
  }

  const chip = KEY_CHIP[p.key]
  // The media prices ride along unchanged: a PUT replaces every price the model has.
  const current: ModelPrices = prices ?? {
    input_per_m: m.input_per_m,
    output_per_m: m.output_per_m,
    cache_write_per_m: m.cache_write_per_m,
    cache_read_per_m: m.cache_read_per_m,
    per_image: m.per_image,
    per_input_image: m.per_input_image,
    per_second: m.per_second,
  }
  const media = mediaLines(m)
  const tokenPriced = COLS.some(([, field]) => m[field] !== null)
  const form = !m.free && (!m.priced || editing)
  const anyBad = Object.values(bad).some(Boolean)
  const stop = (e: React.SyntheticEvent) => e.stopPropagation()

  const save = async () => {
    if (await apply(api.putModel(m.provider, m.id, { ...current, file: m.source }))) {
      setEditing(false)
      setPrices(null)
    }
  }

  return (
    <div className="model-details nodrag nowheel" onKeyDown={stop} onKeyUp={stop}>
      <div className="model-details-head">
        <span>{provider}</span> <span className={`settings-chip ${chip.cls}`}>{chip.text}</span>
      </div>
      {!m.priced && <div className="model-details-warn" role="alert">{NO_PRICE_NOTE}</div>}
      {m.free ? (
        <div className="model-details-prices">
          <b>{FREE_TEXT}</b>
        </div>
      ) : form ? (
        <div className="model-details-form">
          {COLS.map(([label, field]) => (
            <label key={field}>
              {label}{' '}
              <PriceInput
                label={label}
                value={current[field]}
                onCommit={(v) => setPrices({ ...current, [field]: v })}
                onValidity={(b) => setBad((s) => ({ ...s, [field]: b }))}
                disabled={locked}
              />
            </label>
          ))}
          <div className="model-details-actions">
            <button type="button" disabled={locked || anyBad} onClick={() => void save()}>
              Save price
            </button>
            {m.priced && (
              <button
                type="button"
                onClick={() => {
                  setEditing(false)
                  setPrices(null)
                  setBad({})
                }}
              >
                Cancel
              </button>
            )}
          </div>
        </div>
      ) : (
        <div className="model-details-prices">
          {(tokenPriced || !media.length) &&
            COLS.map(([label, field]) => (
              <span key={field}>
                <span>{label}</span> <b>{money(m[field])}</b>
              </span>
            ))}
          {!locked && (
            <button type="button" onClick={() => setEditing(true)}>
              Edit
            </button>
          )}
        </div>
      )}
      {media.length > 0 && (
        <div className="model-details-prices">
          {media.map(([label, text]) => (
            <span key={label}>
              <span>{label}</span> <b>{text}</b>
            </span>
          ))}
        </div>
      )}
      {error && <div className="model-details-warn">{error}</div>}
      <button type="button" className="settings-ghost" onClick={openSettings}>
        open in Settings
      </button>
      {settingsWindow}
    </div>
  )
}
