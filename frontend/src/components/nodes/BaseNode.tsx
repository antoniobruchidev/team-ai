import { Handle, Position, type NodeProps } from '@xyflow/react'
import { memo } from 'react'
import type { PortInfo } from '../../types'
import { GROUP_TYPE, insideCount, isBox, type HarnessFlowNode } from '../../store/flow'
import { useApprovals } from '../../store/approvals'
import { boxRunStatus, useRun } from '../../store/run'
import { TOOL_IN, TOOL_OUT } from '../../store/workflow'
import NodeNotices from './NodeNotices'
import OperatorBody from './OperatorBody'
import RunValue from './RunValue'
import StorageBody from '../storage/StorageBody'

function summarize(config: Record<string, unknown>): string {
  if (typeof config.model === 'string' && config.model) return config.model
  for (const key of ['text', 'code']) {
    const v = config[key]
    if (typeof v === 'string' && v) return v.length > 40 ? `${v.slice(0, 40)}…` : v
  }
  return ''
}

/** `optional`: mark a port that is not required with `?` (a box's optional inputs). */
function renderPort(port: PortInfo, side: 'in' | 'out', optional = false, connectable = true) {
  return (
    <div key={port.name} className={`hport hport-${side}`}>
      <Handle
        type={side === 'in' ? 'target' : 'source'}
        position={side === 'in' ? Position.Left : Position.Right}
        id={port.name}
        isConnectable={connectable}
        data-type={port.type}
        className={port.required ? 'hhandle req' : 'hhandle opt'}
        title={`${port.name}: ${port.type}`}
      />
      <span className="hport-name">{optional && !port.required ? `${port.name}?` : port.name}</span>
    </div>
  )
}

function BaseNode({ data, selected, isConnectable }: NodeProps<HarnessFlowNode>) {
  const { node, info, ports, readOnly } = data
  const color = typeof info?.ui.color === 'string' ? info.ui.color : 'var(--mut)'
  const summary = summarize(node.config).split('\n')[0]
  const run = useRun((s) => s.nodes[node.id])
  const box = isBox(node, info)
  // A box never runs itself: its state is the combined state of what runs inside it.
  const boxStatus = useRun((s) => (box ? boxRunStatus(s.nodes, node.id) : undefined))
  const runStatus = box ? boxStatus : run?.status
  const writing = useRun((s) => s.pendingWrites.find((w) => w.nodeId === node.id)?.approvalId)
  const canBeTool = node.type !== 'goal' && node.type !== 'operator'
  const status = runStatus && runStatus !== 'idle' ? ` node-${runStatus}` : ''
  return (
    <div
      className={`hnode${box ? ' hnode-box' : ''}${selected ? ' selected' : ''}${status}`}
      title={!box && run?.status === 'failed' ? run.error : undefined}
    >
      <div className="hnode-head" style={{ background: color }}>
        <span className="hnode-title">{node.title || info?.title || node.type}</span>
        {!box && run && run.iteration > 1 && <span className="hnode-iter">iter {run.iteration}</span>}
        {runStatus === 'done' && <span className="hnode-check" aria-label="done">✓</span>}
        <span className="hnode-type">{node.type}</span>
      </div>
      {box && (
        <div className="hnode-box-meta">
          {node.type === GROUP_TYPE ? (
            <span className="hnode-box-tag">not published</span>
          ) : (
            <span className="hnode-box-name">{info?.library?.registry_name ?? node.type}</span>
          )}
          <span className="hnode-box-inside">{`${insideCount(node, info)} inside`}</span>
        </div>
      )}
      {summary && <div className="hnode-summary">{summary}</div>}
      <div className="hnode-ports">
        <div className="hnode-col">
          {ports.inputs.map((p) => renderPort(p, 'in', box, isConnectable))}
        </div>
        <div className="hnode-col hnode-col-out">
          {ports.outputs.map((p) => renderPort(p, 'out', false, isConnectable))}
        </div>
      </div>
      {canBeTool && (
        <Handle type="source" position={Position.Top} id={TOOL_OUT} isConnectable={isConnectable} className="hhandle tool" title="offer this node as a tool to an LLM" />
      )}
      {info?.accepts_tools && (
        <Handle type="target" position={Position.Bottom} id={TOOL_IN} isConnectable={isConnectable} className="hhandle tool" title="tools: attach tool nodes" />
      )}
      {(canBeTool || info?.accepts_tools) && (
        <div className="hnode-tools">
          <span>{info?.accepts_tools ? 'tools' : ''}</span>
          <span>{canBeTool ? 'as tool' : ''}</span>
        </div>
      )}
      <NodeNotices node={node} info={info} readOnly={readOnly} />
      {node.type === 'operator' && <OperatorBody outputs={ports.outputs} />}
      {node.type === 'storage' && (
        <StorageBody
          nodeId={node.id}
          managed={node.config.kind !== 'folder' && node.config.kind !== 'server'}
          serverFolder={node.config.kind === 'server' ? { server: String(node.config.server ?? ''), folder: String(node.config.folder ?? '') } : undefined}
        />
      )}
      {writing !== undefined && (
        <button type="button" className="hnode-approve nodrag" onClick={() => useApprovals.getState().showWrite(writing)}>
          Approve write…
        </button>
      )}
      {node.type === 'agent_step' && run?.status === 'waiting' && (
        <div className="hnode-notice">waiting for its agent</div>
      )}
      {!box && run && <RunValue nodeId={node.id} />}
    </div>
  )
}

export default memo(BaseNode)
