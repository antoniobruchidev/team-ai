import { useRun } from '../../store/run'
import { fmtClock } from './format'

export default function LogTab() {
  const log = useRun((s) => s.log)
  if (!log.length) return <div className="rp-empty">No log lines</div>
  return (
    <div className="rp-log">
      {log.map((l, i) => (
        <div key={i} className={`rp-logline lvl-${l.level}`}>
          <span className="rp-ts">{fmtClock(l.ts)}</span>
          {l.nodeId && <span className="rp-node">[{l.nodeId}]</span>}
          <span>{l.message}</span>
        </div>
      ))}
    </div>
  )
}
