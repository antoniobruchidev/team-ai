import { Handle, Position, type NodeProps } from '@xyflow/react'
import { memo } from 'react'
import type { PortInfo } from '../../types'
import type { HarnessFlowNode } from '../../store/flow'
import { useApprovals } from '../../store/approvals'
import { useRun } from '../../store/run'
import { TOOL_IN, TOOL_OUT } from '../../store/workflow'
import NodeNotices from './NodeNotices'
import OperatorBody from './OperatorBody'
import StorageBody from '../storage/StorageBody'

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
  const run = useRun((s) => s.nodes[node.id])
  const writing = useRun((s) => s.pendingWrites.find((w) => w.nodeId === node.id)?.approvalId)
  const canBeTool = node.type !== 'goal' && node.type !== 'operator'
  const status = run && run.status !== 'idle' ? ` node-${run.status}` : ''
  return (
    <div
      className={`hnode${selected ? ' selected' : ''}${status}`}
      title={run?.status === 'failed' ? run.error : undefined}
    >
      <div className="hnode-head" style={{ background: color }}>
        <span className="hnode-title">{node.title || info?.title || node.type}</span>
        {run && run.iteration > 1 && <span className="hnode-iter">iter {run.iteration}</span>}
        {run?.status === 'done' && <span className="hnode-check" aria-label="done">✓</span>}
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
      {canBeTool && (
        <Handle type="source" position={Position.Top} id={TOOL_OUT} className="hhandle tool" title="offer this node as a tool to an LLM" />
      )}
      {info?.accepts_tools && (
        <Handle type="target" position={Position.Bottom} id={TOOL_IN} className="hhandle tool" title="tools: attach tool nodes" />
      )}
      {(canBeTool || info?.accepts_tools) && (
        <div className="hnode-tools">
          <span>{info?.accepts_tools ? 'tools' : ''}</span>
          <span>{canBeTool ? 'as tool' : ''}</span>
        </div>
      )}
      <NodeNotices node={node} info={info} />
      {node.type === 'operator' && <OperatorBody outputs={ports.outputs} />}
      {node.type === 'storage' && <StorageBody nodeId={node.id} managed={node.config.kind !== 'folder'} />}
      {writing !== undefined && (
        <button type="button" className="hnode-approve nodrag" onClick={() => useApprovals.getState().showWrite(writing)}>
          Approve write…
        </button>
      )}
      {run?.preview && <div className="hnode-preview">{run.preview}</div>}
    </div>
  )
}

export default memo(BaseNode)
