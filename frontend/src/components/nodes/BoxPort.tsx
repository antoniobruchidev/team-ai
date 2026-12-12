// A box's input or output port, drawn on the inside view of a box (the desktop's BoxView and the TV).
import { Handle, Position, type NodeProps } from '@xyflow/react'
import { memo } from 'react'
import type { BoxPortNode } from '../../store/boxFlow'

/** A box input (on the left, wired into the inside) or output (on the right), drawn dashed. */
const BoxPort = memo(function BoxPort({ data }: NodeProps<BoxPortNode>) {
  return (
    <div className={`box-port box-port-${data.side}`}>
      {data.side === 'out' && <Handle type="target" position={Position.Left} id="in" isConnectable={false} />}
      <span>{data.label}</span>
      {data.side === 'in' && <Handle type="source" position={Position.Right} id="out" isConnectable={false} />}
    </div>
  )
})

export default BoxPort
