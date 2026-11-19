import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { api } from '../api/client'
import { useServices } from '../store/services'
import type { ServiceEntry } from '../types'
import { DOLLARS_ERR, PriceInput } from './settings/PriceInput'
import { SERVICE_KEY_CHIP, servicePrice } from './settings/prices'
import { SettingsWindow } from './settings/SettingsWindow'

export const NO_SERVICE_PRICE_NOTE = 'No price for this service. Its use is counted as $0 until it has one.'
export const NOT_IN_SERVICES_NOTE = 'Not in Settings → Services: its use is counted as $0.'

function ServiceCard({ s, locked, openSettings }: { s: ServiceEntry; locked: boolean; openSettings: () => void }) {
  const apply = useServices((st) => st.apply)
  const [price, setPrice] = useState<number | null>(null)
  const [bad, setBad] = useState(false)
  const chip = SERVICE_KEY_CHIP[s.key_state]
  const name = s.title || s.id
  const save = () =>
    void apply(api.putService(s.id, { title: s.title, charge: s.charge, unit: s.unit, per: s.per, price, key: s.key, provider: s.provider ?? null, gpu: s.gpu ?? null, sites: s.sites ?? [], file: s.source }))
  return (
    <div className="model-details" data-testid={`service-card-${s.id}`}>
      <div className="model-details-head">
        <span>{name}</span> <span className={`settings-chip ${chip.cls}`}>{chip.text}</span>
      </div>
      {s.price === null ? (
        <>
          <div className="model-details-warn" role="alert">{NO_SERVICE_PRICE_NOTE}</div>
          <div className="model-details-form">
            <label>
              {s.charge === 'hour' ? 'USD per hour' : `USD per ${s.per === 1 ? '' : `${s.per} `}${s.unit ?? 'unit'}`}{' '}
              <PriceInput label={`${name} price`} value={price} errText={DOLLARS_ERR} onCommit={setPrice} onValidity={setBad} disabled={locked} />
            </label>
            <div className="model-details-actions">
              <button type="button" disabled={locked || bad || price === null} onClick={save}>
                Save price
              </button>
            </div>
          </div>
        </>
      ) : (
        <div>{servicePrice(s)}</div>
      )}
      {s.sites && s.sites.length > 0 && <div>Sites: {s.sites.join(', ')}</div>}
      <button type="button" className="settings-ghost" onClick={openSettings}>
        open in Settings
      </button>
    </div>
  )
}

/** The paid services a node declares, under its config: price and key state, and an inline price when it has none. */
export function ServiceDetails({ ids, locked }: { ids: string[]; locked: boolean }) {
  const data = useServices((s) => s.data)
  const error = useServices((s) => s.error)
  const load = useServices((s) => s.load)
  const [settingsOpen, setSettingsOpen] = useState(false)

  useEffect(() => {
    if (!useServices.getState().data) void useServices.getState().load()
  }, [])

  const stop = (e: React.SyntheticEvent) => e.stopPropagation()
  const openSettings = () => setSettingsOpen(true)
  if (!data) {
    return error ? (
      <div className="model-details model-details-warn nodrag nowheel">
        <span>{error}</span>
        <button type="button" onClick={() => void load()}>
          Retry
        </button>
      </div>
    ) : null
  }
  return (
    <div className="service-details nodrag nowheel" onKeyDown={stop} onKeyUp={stop}>
      {ids.map((id) => {
        const s = data.services.find((x) => x.id === id)
        return s ? (
          <ServiceCard key={id} s={s} locked={locked} openSettings={openSettings} />
        ) : (
          <div key={id} className="model-details" data-testid={`service-card-${id}`}>
            <div className="model-details-head">
              <span>{id}</span>
            </div>
            <div className="model-details-warn" role="alert">{NOT_IN_SERVICES_NOTE}</div>
            <button type="button" className="settings-ghost" onClick={openSettings}>
              open in Settings
            </button>
          </div>
        )
      })}
      {error && <div className="model-details-warn">{error}</div>}
      {settingsOpen && createPortal(<SettingsWindow initialTab="services" onClose={() => setSettingsOpen(false)} />, document.body)}
    </div>
  )
}
