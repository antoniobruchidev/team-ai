import { Fragment, useEffect, useMemo } from 'react'
import { costByNode, useRun, type ServiceUse } from '../../store/run'
import { useServices } from '../../store/services'
import type { ServiceEntry } from '../../types'
import { fmtCost } from './format'

const quantity = (q: number) => q.toLocaleString('en-US', { maximumFractionDigits: 4, useGrouping: false })

/** `pdf-parse: 340 page, $0.51`: the unit comes from Settings, and a service missing there shows none. */
function serviceLine(id: string, use: ServiceUse, known: ServiceEntry | undefined): string {
  const unit = known ? (known.charge === 'hour' ? 'hour' : (known.unit ?? '')) : ''
  return `${id}: ${quantity(use.quantity)}${unit ? ` ${unit}` : ''}, ${fmtCost(use.cost)}`
}

export default function CostTab() {
  const cost = useRun((s) => s.cost)
  const tokensIn = useRun((s) => s.tokensIn)
  const tokensOut = useRun((s) => s.tokensOut)
  const timeline = useRun((s) => s.timeline)
  const services = useRun((s) => s.services)
  const warnings = useRun((s) => s.warnings)
  const catalog = useServices((s) => s.data)
  const perNode = useMemo(() => costByNode(timeline), [timeline])
  const usesServices = Object.keys(services).length > 0

  useEffect(() => {
    if (usesServices && !useServices.getState().data) void useServices.getState().load()
  }, [usesServices])

  return (
    <div className="rp-cost">
      <div className="rp-totals">
        <span>total <b>{fmtCost(cost)}</b></span>
        <span>tokens in <b>{tokensIn}</b></span>
        <span>tokens out <b>{tokensOut}</b></span>
      </div>
      {perNode.length > 0 && (
        <table className="rp-table">
          <thead>
            <tr>
              <th>Node</th>
              <th>Runs</th>
              <th>Tokens</th>
              <th>Cost</th>
            </tr>
          </thead>
          <tbody>
            {perNode.map(([id, r]) => (
              <Fragment key={id}>
                <tr>
                  <td>{r.title}</td>
                  <td>{r.runs}</td>
                  <td>{r.tokens}</td>
                  <td>{fmtCost(r.cost)}</td>
                </tr>
                {Object.entries(services[id] ?? {}).map(([sid, use]) => (
                  <tr key={`s:${sid}`} className="rp-service">
                    <td colSpan={4}>{serviceLine(sid, use, catalog?.services.find((x) => x.id === sid))}</td>
                  </tr>
                ))}
                {(warnings[id] ?? []).map((w) => (
                  <tr key={`w:${w}`} className="rp-warn">
                    <td colSpan={4}>{w}</td>
                  </tr>
                ))}
              </Fragment>
            ))}
          </tbody>
        </table>
      )}
    </div>
  )
}
