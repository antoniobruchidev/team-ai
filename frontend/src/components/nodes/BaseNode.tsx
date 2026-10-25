import { Handle, Position, type NodeProps } from '@xyflow/react'
import { memo } from 'react'
import type { PortInfo } from '../../types'
import type { HarnessFlowNode } from '../../store/flow'

function summarize(config: Record<string, unknown>): string {
  if (typeof config.model === 'string' && config.model) return config.model
  for (const key of ['text', 'code']) {
    const v = config[key]
    if (typeof v === 'string' && v) return v.length > 40 ? `${v.slice(0, 40)}…` : v
  }
  return ''
}

function renderPort(port: PortInfo, side: 'in' | 'out') {
  return (
    <div key={port.name} className={`hport hport-${side}`}>
      <Handle
        type={side === 'in' ? 'target' : 'source'}
        position={side === 'in' ? Position.Left : Position.Right}
        id={port.name}
        data-type={port.type}
        className={port.required ? 'hhandle req' : 'hhandle opt'}
        title={`${port.name}: ${port.type}`}
      />
      <span className="hport-name">{port.name}</span>
    </div>
  )
}

function BaseNode({ data, selected }: NodeProps<HarnessFlowNode>) {
  const { node, info, ports } = data
  const color = typeof info?.ui.color === 'string' ? info.ui.color : 'var(--mut)'
  const summary = summarize(node.config).split('\n')[0]
  return (
    <div className={`hnode${selected ? ' selected' : ''}`}>
      <div className="hnode-head" style={{ background: color }}>
        <span className="hnode-title">{node.title || info?.title || node.type}</span>
        <span className="hnode-type">{node.type}</span>
      </div>
      {summary && <div className="hnode-summary">{summary}</div>}
      <div className="hnode-ports">
        <div className="hnode-col">
          {ports.inputs.map((p) => renderPort(p, 'in'))}
        </div>
        <div className="hnode-col hnode-col-out">
          {ports.outputs.map((p) => renderPort(p, 'out'))}
        </div>
      </div>
    </div>
  )
}

export default memo(BaseNode)
