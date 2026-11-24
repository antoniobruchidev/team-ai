import { useEffect, useRef, useState } from 'react'
import { api, type VoiceReply } from '../../api/client'
import { ClipRecorder } from './recorder'

type Phase = 'idle' | 'recording' | 'review' | 'sending'
type Clip = { blob: Blob; url: string; secs: number }

/** What the phone shows for a gesture command's outcome: `ok` copy goes in the note, the rest is an error. */
function gestureOutcome(g: NonNullable<VoiceReply['gesture']>): { ok: boolean; text: string } {
  if (g.action === 'start') {
    if (g.status === 'active') return { ok: true, text: "Gestures on: the computer's camera is tracking" }
    if (g.status === 'stopped') return { ok: false, text: 'Gestures were stopped before they started.' }
    if (g.status === 'permission_required')
      return { ok: false, text: "Allow the camera on the computer, in the browser's prompt or with Enable camera" }
    if (g.status === 'tracking_failed') return { ok: false, text: 'Hand tracking could not load on the computer' }
    if (g.status === 'tracking_slow')
      return { ok: false, text: 'Hand tracking is still loading on the computer: say it again in a moment' }
    return { ok: false, text: "The computer's camera is unavailable: check it and say it again" }
  }
  if (g.status === 'stopped') return { ok: true, text: "Gestures off: the computer's camera is released" }
  return { ok: false, text: 'Gestures may still be on: check the computer' }
}

const fmt = (secs: number) => `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, '0')}`

/** The phone's red record button: record, review, then send. Nothing leaves the phone before Send. */
export default function Recorder({
  slug,
  running,
  before,
  onDone,
  onCancel,
  onBusy,
}: {
  slug: string
  running: boolean
  /** Runs at Send, just before the clip is uploaded (Task 7 sends Esc here). */
  before?: () => Promise<void>
  /** Called after a successful send (with the note shown) or a discard. */
  onDone?: (sent?: string) => void
  /** When given, the idle view offers a Back button that calls it. */
  onCancel?: () => void
  /** Called with true from recording until the clip is sent or discarded, and false again. */
  onBusy?: (busy: boolean) => void
}) {
  const [phase, setPhase] = useState<Phase>('idle')
  const [secs, setSecs] = useState(0)
  const [clip, setClip] = useState<Clip | null>(null)
  const [note, setNote] = useState('')
  const [error, setError] = useState('')
  const rec = useRef<ClipRecorder | null>(null)
  const startedAt = useRef(0)
  const busy = useRef(false)
  const urlRef = useRef<string | null>(null)
  const audio = useRef<HTMLAudioElement>(null)

  const secure = window.isSecureContext
  const reason = !secure ? 'HTTPS is needed for the microphone' : ''
  // Gesture commands go to the desktop, not the Operator: they work while it is stopped.
  const hint = running
    ? 'Tap to talk · keyboard off'
    : 'The operator is not running: only \u201cstart gestures\u201d and \u201cstop gestures\u201d work now.'

  const busyCb = useRef(onBusy)
  useEffect(() => {
    busyCb.current = onBusy
  })
  useEffect(() => {
    busyCb.current?.(phase !== 'idle')
  }, [phase])
  useEffect(() => () => busyCb.current?.(false), [])

  useEffect(
    () => () => {
      rec.current?.dispose()
      if (urlRef.current) URL.revokeObjectURL(urlRef.current)
    },
    [],
  )

  useEffect(() => {
    if (phase !== 'recording') return
    const id = setInterval(() => setSecs(Math.floor((Date.now() - startedAt.current) / 1000)), 250)
    return () => clearInterval(id)
  }, [phase])

  const drop = () => {
    if (urlRef.current) URL.revokeObjectURL(urlRef.current)
    urlRef.current = null
    setClip(null)
  }

  const toReview = (blob: Blob, elapsed: number) => {
    const url = URL.createObjectURL(blob)
    urlRef.current = url
    setClip({ blob, url, secs: elapsed })
    setPhase('review')
  }

  const stop = async () => {
    const r = rec.current
    if (!r || busy.current) return
    busy.current = true
    const elapsed = Math.min(300, Math.round((Date.now() - startedAt.current) / 1000))
    const blob = await r.stop()
    rec.current = null
    busy.current = false
    if (!blob) {
      setPhase('idle')
      return
    }
    toReview(blob, elapsed)
  }

  const start = () => {
    if (busy.current || reason) return
    busy.current = true
    setError('')
    setNote('')
    const r = new ClipRecorder(
      () => void stop(),
      (blob) => {
        // The browser ended the recording by itself (microphone revoked, recorder error).
        rec.current = null
        const elapsed = Math.min(300, Math.round((Date.now() - startedAt.current) / 1000))
        if (blob) toReview(blob, elapsed)
        else setPhase('idle')
        setError('Recording stopped unexpectedly')
      },
    )
    rec.current = r
    // getUserMedia must be called inside the tap itself, or iOS drops the user gesture.
    r.start().then(
      () => {
        busy.current = false
        if (rec.current !== r) return
        startedAt.current = Date.now()
        setSecs(0)
        setPhase('recording')
      },
      (e: unknown) => {
        r.dispose()
        busy.current = false
        if (rec.current === r) rec.current = null
        setError(`Microphone unavailable: ${e instanceof Error ? e.message : String(e)}`)
        setPhase('idle')
      },
    )
  }

  const send = async () => {
    if (!clip || busy.current) return
    busy.current = true
    setError('')
    setPhase('sending')
    try {
      await before?.()
      const { text, gesture } = await api.sendVoice(slug, clip.blob)
      drop()
      const outcome = gesture ? gestureOutcome(gesture) : null
      const sent = outcome ? outcome.text : text ? `sent: "${text}"` : 'nothing heard'
      if (outcome && !outcome.ok) setError(sent)
      else setNote(sent)
      setPhase('idle')
      onDone?.(sent)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
      setPhase('review')
    } finally {
      busy.current = false
    }
  }

  const discard = () => {
    drop()
    setError('')
    setPhase('idle')
    onDone?.()
  }

  const play = () => {
    void audio.current?.play()?.catch(() => undefined)
  }

  if (phase === 'recording') {
    return (
      <>
        <button type="button" className="rec on" aria-label="Stop" onClick={() => void stop()} />
        <div className="rec-timer">● {fmt(secs)}</div>
        <div className="rec-hint">Tap to stop · stops by itself at 5:00</div>
      </>
    )
  }

  if (phase === 'review' || phase === 'sending') {
    const sending = phase === 'sending'
    return (
      <>
        {clip && <audio ref={audio} src={clip.url} preload="auto" />}
        <div className="rec-hint">{fmt(clip?.secs ?? 0)} recorded · nothing uploaded yet</div>
        {error && <div className="opnode-error">{error}</div>}
        <div className="rec-btns">
          <button type="button" className="rec-bad" disabled={sending} onClick={discard}>
            Discard
          </button>
          <button type="button" disabled={sending} onClick={play}>
            ▶ Play
          </button>
          <button type="button" className="rec-send" disabled={sending} onClick={() => void send()}>
            {sending ? 'Sending…' : 'Send'}
          </button>
        </div>
      </>
    )
  }

  return (
    <>
      {note && <div className="rec-hint">{note}</div>}
      {error && <div className="opnode-error">{error}</div>}
      <button type="button" className="rec" aria-label="Record" disabled={!!reason} onClick={start} />
      <div className="rec-hint">{reason || hint}</div>
      {onCancel && (
        <button type="button" onClick={onCancel}>
          Back
        </button>
      )}
    </>
  )
}
