import { useEffect, useRef } from 'react'
import type { MoveExampleData } from '../../api/client'
import type { LiveView } from '../../moves/capture'
import { durationOf, figureOf, frameAt, type FigureFrame } from '../../moves/figure'

/** The camera's 4:3 image, so the canvas edge is the camera's edge. */
const W = 240
const H = 180
const HOLD_MS = 600

const colours = () => {
  const style = getComputedStyle(document.documentElement)
  return {
    line: style.getPropertyValue('--acc').trim() || '#5aa9ff',
    dot: style.getPropertyValue('--ok').trim() || '#4cc38a',
  }
}

/** Draws one frame's pose lines and hand points over the whole camera image area. */
function drawFigure(ctx: CanvasRenderingContext2D, frame: FigureFrame, aspect: number, c: ReturnType<typeof colours>) {
  const fig = figureOf(frame, aspect, W, H)
  ctx.strokeStyle = c.line
  ctx.lineWidth = 3
  ctx.lineCap = 'round'
  ctx.beginPath()
  for (const [x1, y1, x2, y2] of fig.lines) {
    ctx.moveTo(x1, y1)
    ctx.lineTo(x2, y2)
  }
  ctx.stroke()
  ctx.fillStyle = c.dot
  for (const [x, y] of fig.dots) ctx.fillRect(x - 2, y - 2, 4, 4)
}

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
    const c = colours()
    const aspect = example.aspect ?? 4 / 3
    const span = durationOf(example) + HOLD_MS
    const t0 = performance.now()
    let raf = 0
    const draw = (now: number) => {
      const frame = frameAt(example.frames, Math.min((now - t0) % span, durationOf(example)))
      ctx.clearRect(0, 0, W, H)
      if (frame) drawFigure(ctx, frame, aspect, c)
      raf = requestAnimationFrame(draw)
    }
    raf = requestAnimationFrame(draw)
    return () => cancelAnimationFrame(raf)
  }, [example])
  return <canvas ref={ref} className="moves-figure" width={W} height={H} role="img" aria-label="Stick figure of the move" />
}

/** The camera as the owner sees a mirror, with the tracked points on top, so they can check they
 *  are in view. Drawn on screen each frame and never kept: a recording stays numbers only. */
export function LiveCamera({ live }: { live: () => LiveView | null }) {
  const ref = useRef<HTMLCanvasElement>(null)
  useEffect(() => {
    const ctx = ref.current?.getContext('2d')
    if (!ctx) return
    const c = colours()
    let raf = 0
    const draw = () => {
      const view = live()
      ctx.clearRect(0, 0, W, H)
      if (view && view.video.videoWidth) {
        const aspect = view.video.videoWidth / view.video.videoHeight
        const w = Math.min(W, H * aspect)
        const h = w / aspect
        ctx.save()
        ctx.translate(W, 0)
        ctx.scale(-1, 1) // a mirror, like the tracked points
        ctx.drawImage(view.video, (W - w) / 2, (H - h) / 2, w, h)
        ctx.restore()
        if (view.frame) drawFigure(ctx, view.frame, aspect, c)
      }
      raf = requestAnimationFrame(draw)
    }
    raf = requestAnimationFrame(draw)
    return () => cancelAnimationFrame(raf)
  }, [live])
  return <canvas ref={ref} className="moves-figure" width={W} height={H} role="img" aria-label="Live camera with your tracked points" />
}
