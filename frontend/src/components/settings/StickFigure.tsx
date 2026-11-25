import { useEffect, useRef } from 'react'
import type { MoveExampleData } from '../../api/client'
import { durationOf, figureOf, frameAt } from '../../moves/figure'

const W = 240
const H = 200
const HOLD_MS = 600

/** Plays a recorded example as a stick figure (pose lines, hand points) at its recorded timing,
 *  looping with a short pause. Numbers only: nothing of the camera image is kept. */
export function StickFigure({ example }: { example: MoveExampleData | null }) {
  const ref = useRef<HTMLCanvasElement>(null)
  useEffect(() => {
    const ctx = ref.current?.getContext('2d')
    if (!example || !ctx) {
      ctx?.clearRect(0, 0, W, H)
      return
    }
    const style = getComputedStyle(document.documentElement)
    const line = style.getPropertyValue('--acc').trim() || '#5aa9ff'
    const dot = style.getPropertyValue('--ok').trim() || '#4cc38a'
    const aspect = example.aspect ?? 4 / 3
    const span = durationOf(example) + HOLD_MS
    const t0 = performance.now()
    let raf = 0
    const draw = (now: number) => {
      const frame = frameAt(example.frames, Math.min((now - t0) % span, durationOf(example)))
      ctx.clearRect(0, 0, W, H)
      if (frame) {
        const fig = figureOf(frame, aspect, W, H)
        ctx.strokeStyle = line
        ctx.lineWidth = 3
        ctx.lineCap = 'round'
        ctx.beginPath()
        for (const [x1, y1, x2, y2] of fig.lines) {
          ctx.moveTo(x1, y1)
          ctx.lineTo(x2, y2)
        }
        ctx.stroke()
        ctx.fillStyle = dot
        for (const [x, y] of fig.dots) ctx.fillRect(x - 1.5, y - 1.5, 3, 3)
      }
      raf = requestAnimationFrame(draw)
    }
    raf = requestAnimationFrame(draw)
    return () => cancelAnimationFrame(raf)
  }, [example])
  return <canvas ref={ref} className="moves-figure" width={W} height={H} role="img" aria-label="Stick figure of the move" />
}
