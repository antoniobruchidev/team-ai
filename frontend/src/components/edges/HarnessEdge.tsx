import { BaseEdge, getBezierPath, useInternalNode, type EdgeProps } from '@xyflow/react'
import { memo } from 'react'
import { TOOL_OUT } from '../../store/workflow'
import { LOOP_GAP, isBackward, loopPath } from './path'

/**
 * The one edge type the canvas uses. Forward edges are plain beziers; an edge whose target is at
 * or left of its source (loop feedback, and any back-edge) is routed as a loop that dips below
 * both cards, so it stays visible and clickable instead of running under the nodes.
 */
function HarnessEdge({
  id,
  source,
  target,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  markerEnd,
  style,
  interactionWidth,
  data,
  sourceHandleId,
}: EdgeProps) {
  const src = useInternalNode(source)
  const tgt = useInternalNode(target)
  let path: string
  if (isBackward(sourceX, targetX) && sourceHandleId !== TOOL_OUT) {
    const bottom = (n: typeof src) =>
      n ? n.internals.positionAbsolute.y + (n.measured.height ?? 0) : Number.NEGATIVE_INFINITY
    const belowY = Math.max(bottom(src), bottom(tgt), sourceY, targetY) + LOOP_GAP
    const lane = typeof data?.lane === 'number' ? data.lane : 0
    path = loopPath(sourceX, sourceY, targetX, targetY, belowY, lane)
  } else {
    ;[path] = getBezierPath({ sourceX, sourceY, sourcePosition, targetX, targetY, targetPosition })
  }
  return <BaseEdge id={id} path={path} markerEnd={markerEnd} style={style} interactionWidth={interactionWidth} />
}

export default memo(HarnessEdge)
