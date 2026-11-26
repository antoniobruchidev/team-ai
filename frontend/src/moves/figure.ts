/**
 * Stick-figure geometry for the Moves tab's Show and preview: MediaPipe's pose connections plus
 * the hands' points, from a recorded example's numbers. Platform-free; StickFigure draws it.
 */
import type { MoveExampleData, MoveFrameData } from '../api/client'
import { CAMERA_MARGIN } from '../gestures/hands'

/** The pose connections worth drawing: face to shoulders, arms, torso, legs (indexes into the 33 points). */
export const POSE_LINES: [number, number][] = [
  [0, 11], [0, 12], [11, 12], [11, 13], [13, 15], [12, 14], [14, 16],
  [11, 23], [12, 24], [23, 24], [23, 25], [25, 27], [24, 26], [26, 28],
]
/** MediaPipe's hand connections (21 points). */
export const HAND_LINES: [number, number][] = [
  [0, 1], [1, 2], [2, 3], [3, 4], [0, 5], [5, 6], [6, 7], [7, 8], [5, 9], [9, 10], [10, 11], [11, 12],
  [9, 13], [13, 14], [14, 15], [15, 16], [13, 17], [17, 18], [18, 19], [19, 20], [0, 17],
]
/** The pose points seen less than this are not drawn. */
const VISIBLE = 0.3

export interface Figure {
  /** [x1, y1, x2, y2] in drawing pixels. */
  lines: [number, number, number, number][]
  /** Hand joints, [x, y]. */
  dots: [number, number][]
}

/** The frame at time `t` ms (the last one whose time has passed); null for no frames. */
export function frameAt(frames: MoveFrameData[], t: number): MoveFrameData | null {
  let at: MoveFrameData | null = null
  for (const f of frames) {
    if (f.t > t) break
    at = f
  }
  return at ?? frames[0] ?? null
}

/** How long one playback of the example lasts, ms. */
export const durationOf = (e: MoveExampleData): number => e.frames[e.frames.length - 1]?.t ?? 0

/** Frames are in 0..1 of the usable area, which leaves CAMERA_MARGIN of the image on each side;
 *  the figure maps them back onto the whole (mirrored) camera image, so nothing the camera saw is cut off. */
const SPAN = 1 - 2 * CAMERA_MARGIN
const whole = (v: number) => CAMERA_MARGIN + v * SPAN

/** The figure for one frame inside a `width`×`height` box showing the whole camera image, kept at
 *  the example's aspect and centred. */
/** A frame's points: a stored example's or the tracker's live one. */
export interface FigureFrame {
  pose: ArrayLike<number> | null
  hands: { pts: ArrayLike<number> }[]
}

export function figureOf(frame: FigureFrame, aspect: number, width: number, height: number): Figure {
  const w = Math.min(width, height * aspect)
  const h = w / aspect
  const ox = (width - w) / 2
  const oy = (height - h) / 2
  const at = (a: ArrayLike<number>, i: number, stride: number): [number, number] => [
    ox + whole(a[i * stride]) * w,
    oy + whole(a[i * stride + 1]) * h,
  ]
  const lines: Figure['lines'] = []
  const dots: Figure['dots'] = []
  const pose = frame.pose
  if (pose) {
    for (const [a, b] of POSE_LINES) {
      if (pose[a * 4 + 3] < VISIBLE || pose[b * 4 + 3] < VISIBLE) continue
      lines.push([...at(pose, a, 4), ...at(pose, b, 4)])
    }
  }
  for (const hand of frame.hands) {
    for (const [a, b] of HAND_LINES) lines.push([...at(hand.pts, a, 3), ...at(hand.pts, b, 3)])
    for (let i = 0; i < 21; i++) dots.push(at(hand.pts, i, 3))
  }
  return { lines, dots }
}
