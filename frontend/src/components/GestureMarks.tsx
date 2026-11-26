import { useSyncExternalStore } from 'react'
import type { MarksSink } from '../gestures/canvasActions'
import type { CanvasBounds } from './CanvasGestures'

const box = (r: DOMRect, b: CanvasBounds) => ({ left: r.left - b.left, top: r.top - b.top, width: r.width, height: r.height })

/**
 * What the moves' pointer marks on the canvas: the blinking candidate box, the focused connection
 * dot, and the wire being pulled with the dot it would connect to lit. The marks are in viewport
 * pixels; this layer sits on the canvas bounds.
 */
export default function GestureMarksLayer({ sink, bounds }: { sink: MarksSink; bounds: CanvasBounds }) {
  const marks = useSyncExternalStore(sink.subscribe, sink.get)
  if (!marks) return null
  const { candidate, focusedPort, wire } = marks
  if (!candidate && !focusedPort && !wire) return null
  return (
    <div
      className="gesture-marks"
      style={{ left: bounds.left, top: bounds.top, width: bounds.width, height: bounds.height }}
      aria-hidden="true"
    >
      {candidate && <div className="gesture-candidate" style={box(candidate, bounds)} />}
      {focusedPort && <div className="gesture-focus-port" style={box(focusedPort, bounds)} />}
      {wire && (
        <>
          <svg className="gesture-wire-svg" width={bounds.width} height={bounds.height}>
            <line
              className="gesture-wire"
              x1={wire.from.x - bounds.left}
              y1={wire.from.y - bounds.top}
              x2={wire.to.x - bounds.left}
              y2={wire.to.y - bounds.top}
            />
          </svg>
          {wire.lit && <div className="gesture-wire-lit" style={box(wire.lit, bounds)} />}
        </>
      )}
    </div>
  )
}
