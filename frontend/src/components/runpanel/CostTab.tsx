import { useMemo } from 'react'
import { costByNode, useRun } from '../../store/run'
import { fmtCost } from './format'

export default function CostTab() {
  const cost = useRun((s) => s.cost)
  const tokensIn = useRun((s) => s.tokensIn)
  const tokensOut = useRun((s) => s.tokensOut)
  const timeline = useRun((s) => s.timeline)
  const perNode = useMemo(() => costByNode(timeline), [timeline])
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
              <tr key={id}>
                <td>{r.title}</td>
                <td>{r.runs}</td>
                <td>{r.tokens}</td>
                <td>{fmtCost(r.cost)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  )
}
