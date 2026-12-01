import { NodeToolbar, Position } from '@xyflow/react'
import type { ReactNode } from 'react'
import { PortValue } from '../OutputView'
import { isBlob } from '../runpanel/format'
import { useRun } from '../../store/run'

const TOKEN = /("(?:\\.|[^"\\])*")(\s*:)?|\b(?:true|false|null)\b|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/g

/** Indented JSON with its keys, strings, numbers and words told apart by colour. */
function Json({ value }: { value: unknown }) {
  const text = JSON.stringify(value, null, 2) ?? ''
  const parts: ReactNode[] = []
  let at = 0
  for (const m of text.matchAll(TOKEN)) {
    if (m.index > at) parts.push(text.slice(at, m.index))
    const kind = m[1] ? (m[2] ? 'key' : 'str') : /^[tfn]/.test(m[0]) ? 'word' : 'num'
    parts.push(
      <span key={m.index} className={`rv-${kind}`}>
        {m[1] ?? m[0]}
      </span>,
    )
    if (m[2]) parts.push(m[2])
    at = m.index + m[0].length
  }
  parts.push(text.slice(at))
  return <pre className="rv-json">{parts}</pre>
}

/** One value shown as what it is: text as text, a number or yes/no as itself, anything else as JSON. */
export function Value({ runId, value }: { runId: string; value: unknown }) {
  if (isBlob(value)) return <PortValue runId={runId} value={value} />
  if (typeof value === 'string') return <div className="rv-text">{value}</div>
  if (value === null || typeof value !== 'object') return <div className="rv-plain">{String(value)}</div>
  return <Json value={value} />
}

/**
 * What a node's last run gave: its error, its text as it streams, or each output port by name.
 * Nothing when it has not run.
 */
export function RunValueCard({ nodeId }: { nodeId: string }) {
  const run = useRun((s) => s.nodes[nodeId])
  const outputs = useRun((s) => (run ? s.outputs[nodeId]?.[run.iteration] : undefined))
  const runId = useRun((s) => s.run?.id ?? '')
  if (!run) return null
  const ports = Object.entries(outputs ?? {})
  let body: ReactNode = null
  if (run.status === 'failed') body = <div className="rv-error">{run.error ?? 'failed'}</div>
  else if (ports.length)
    body = ports.map(([port, value]) => (
      <div key={port} className="rv-port">
        <div className="out-port-name">{port}</div>
        <Value runId={runId} value={value} />
      </div>
    ))
  else if (run.chunks) body = <div className="rv-text">{run.chunks}</div>
  if (!body) return null
  return (
    <div className="rv-card nodrag nopan nowheel" role="group" aria-label="Last run value">
      {body}
    </div>
  )
}

/** The card under a box, only while that box is the one selected. */
export default function RunValue({ nodeId }: { nodeId: string }) {
  return (
    <NodeToolbar position={Position.Bottom} offset={8}>
      <RunValueCard nodeId={nodeId} />
    </NodeToolbar>
  )
}
