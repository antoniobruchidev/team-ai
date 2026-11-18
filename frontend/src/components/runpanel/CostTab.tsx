import { Fragment, useEffect, useMemo } from 'react'
import { costByNode, nodeTitle, useRun, type NodeRunState, type ServiceUse } from '../../store/run'
import { useServices } from '../../store/services'
import type { ServiceEntry } from '../../types'
import { fmtCost } from './format'

const quantity = (q: number) => q.toLocaleString('en-US', { maximumFractionDigits: 4, useGrouping: false })

/** `pdf-parse: 340 page, $0.51`: the unit comes from Settings, and a service missing there shows none. */
function serviceLine(id: string, use: ServiceUse, known: ServiceEntry | undefined): string {
  const unit = known ? (known.charge === 'hour' ? 'hour' : (known.unit ?? '')) : ''
  return `${id}: ${quantity(use.quantity)}${unit ? ` ${unit}` : ''}, ${fmtCost(use.cost)}${known ? '' : ' (not in Settings)'}`
}

interface CostRow {
  title: string
  runs: number | 'running'
  tokens: number
  cost: number
}

/** Per-node rows: finished executions from the timeline, plus any node that spent or warned without one
 * (stopped mid-run, or still on its first iteration), costed from what its current iteration accrued. */
function costRows(
  perNode: [string, { title: string; runs: number; cost: number; tokens: number }][],
  nodes: Record<string, NodeRunState>,
  services: Record<string, Record<string, ServiceUse>>,
  warnings: Record<string, string[]>,
  title: (id: string) => string,
): [string, CostRow][] {
  const rows: [string, CostRow][] = perNode.map(([id, r]) => [id, r])
  const seen = new Set(perNode.map(([id]) => id))
  const spent = Object.keys(nodes).filter((id) => (nodes[id].cost ?? 0) > 0 || (nodes[id].tokens ?? 0) > 0)
  for (const id of [...spent, ...Object.keys(services), ...Object.keys(warnings)]) {
    if (seen.has(id)) continue
    seen.add(id)
    const n = nodes[id]
    const serviceCost = Object.values(services[id] ?? {}).reduce((sum, u) => sum + u.cost, 0)
    const live = n?.status === 'running' || n?.status === 'waiting'
    rows.push([id, { title: title(id), runs: live ? 'running' : 0, tokens: n?.tokens ?? 0, cost: n?.cost ?? serviceCost }])
  }
  return rows
}

export default function CostTab() {
  const cost = useRun((s) => s.cost)
  const tokensIn = useRun((s) => s.tokensIn)
  const tokensOut = useRun((s) => s.tokensOut)
  const timeline = useRun((s) => s.timeline)
  const services = useRun((s) => s.services)
  const warnings = useRun((s) => s.warnings)
  const nodes = useRun((s) => s.nodes)
  const run = useRun((s) => s.run)
  const catalog = useServices((s) => s.data)
  const rows = useMemo(
    () => costRows(costByNode(timeline), nodes, services, warnings, (id) => nodeTitle(id, run)),
    [timeline, nodes, services, warnings, run],
  )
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
      {rows.length > 0 && (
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
            {rows.map(([id, r]) => (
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
