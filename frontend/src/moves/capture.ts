/**
 * Records body frames for the Moves tab with a camera session of its own (never the canvas's):
 * the camera opens when a recording starts and is released when it ends, however it ends. A
 * 3-2-1 countdown, then frames for `ms`, at most 30 a second and at most `max` of them. Only
 * numbers leave the tracker; no image is kept.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import type { BodyFrame } from './bodyTracker'
import { useGestureSession } from '../store/gestureSession'
import { useCameraGestures, type CameraDeps, type CameraStatus } from '../gestures/useCameraGestures'

/** Frames closer than this are dropped (a little under 1/30 s, so a 30 ms camera is kept whole)... */
const MIN_GAP_MS = 1000 / 30 - 4
/** ...and no one-second window holds more than this many, so a recording is at most 30 fps. */
const MAX_PER_SECOND = 30
const GESTURES_STARTED = 'Gestures started, so recording stopped'
/** Fewer frames with a body than this is a recording of nothing. */
const MIN_BODY_FRAMES = 3

export interface LiveView {
  video: HTMLVideoElement
  frame: BodyFrame | null
}

export type CapturePhase = 'idle' | 'starting' | 'recording' | number

export type CaptureResult = { frames: BodyFrame[] } | { error: string } | { cancelled: true }

export interface CaptureOptions {
  /** Seconds counted down before recording. */
  countdown: number
  /** How long to record, ms. */
  ms: number
  /** The most frames kept. */
  max: number
}

const WHY: Partial<Record<CameraStatus, string>> = {
  'permission-required': 'Camera blocked: allow it for this site and try again',
  insecure: 'The camera needs HTTPS or localhost',
  unavailable: 'Camera unavailable: check that a camera is connected and not in use',
  'tracker-failed': 'Body tracking could not load: reload the page and try again',
  'tracker-slow': 'Body tracking is taking long to load: try again in a moment',
}

const noop = () => undefined

export function useCapture(camera?: Partial<CameraDeps>) {
  const [phase, setPhase] = useState<CapturePhase>('idle')
  const kept = useRef<{ frames: BodyFrame[]; last: number; max: number; recent: number[] } | null>(null)
  const aborted = useRef(false)
  const ending = useRef<((cancel: boolean) => void) | null>(null)
  const latest = useRef<BodyFrame | null>(null)
  const onBody = useCallback((f: BodyFrame) => {
    latest.current = f
    const k = kept.current
    if (!k || k.frames.length >= k.max || f.t - k.last < MIN_GAP_MS) return
    while (k.recent.length && k.recent[0] <= f.t - 1000) k.recent.shift()
    if (k.recent.length >= MAX_PER_SECOND) return
    k.recent.push(f.t)
    k.last = f.t
    k.frames.push(f)
  }, [])
  const cam = useCameraGestures({ onFrame: noop, onReset: noop, onBody, deps: camera })
  const camRef = useRef(cam)
  useEffect(() => {
    camRef.current = cam
  })

  const record = useCallback(async (o: CaptureOptions): Promise<CaptureResult> => {
    if (ending.current) return { error: 'Already recording' }
    let cancelled = false
    aborted.current = false
    const gone = (): CaptureResult => (aborted.current ? { error: GESTURES_STARTED } : { cancelled: true })
    let finished = false
    let wake = noop
    ending.current = (cancel) => {
      if (cancel) cancelled = true
      else finished = true
      wake()
    }
    const wait = (ms: number) =>
      new Promise<void>((resolve) => {
        const h = setTimeout(resolve, ms)
        wake = () => {
          clearTimeout(h)
          resolve()
        }
      })
    try {
      setPhase('starting')
      const status = await camRef.current.start()
      if (cancelled || finished) return gone()
      if (status !== 'active') return { error: WHY[status] ?? 'The camera could not start' }
      for (let n = o.countdown; n > 0; n--) {
        setPhase(n)
        await wait(1000)
        if (cancelled || finished) return gone()
      }
      kept.current = { frames: [], last: -Infinity, max: o.max, recent: [] }
      setPhase('recording')
      await wait(o.ms)
      const frames = kept.current.frames
      kept.current = null
      if (cancelled) return gone()
      const t0 = frames[0]?.t ?? 0
      const seen = frames.filter((f) => f.pose).length
      if (seen < MIN_BODY_FRAMES) return { error: "Couldn't see you: step back so your upper body is in view and try again" }
      return { frames: frames.map((f) => ({ ...f, t: f.t - t0 })) }
    } finally {
      kept.current = null
      latest.current = null
      ending.current = null
      camRef.current.stop()
      setPhase('idle')
    }
  }, [])

  /** Ends the recording now and keeps what it has (during the countdown: cancels it). */
  const stop = useCallback(() => ending.current?.(false), [])
  useEffect(() => () => ending.current?.(true), [])
  // Gestures starting in this tab need the camera: a recording under way gives way.
  const gesturesOn = useGestureSession((s) => s.on)
  useEffect(() => {
    if (gesturesOn && ending.current) {
      aborted.current = true
      ending.current(true)
    }
  }, [gesturesOn])
  /** What the camera sees right now, for a live view drawn on screen only (never kept): the
   *  video and the latest body frame; null while no camera is on. */
  const live = useCallback((): LiveView | null => {
    const video = camRef.current.video()
    return video ? { video, frame: latest.current } : null
  }, [])
  return { phase, record, stop, live, stats: cam.stats }
}
