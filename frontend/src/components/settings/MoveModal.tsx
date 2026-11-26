import { useEffect, useRef, useState } from 'react'
import type { MoveExampleData, MoveList, MovePlace, MoveSummary } from '../../api/client'
import type { CameraDeps, TrackingStats } from '../../gestures/useCameraGestures'
import { useCapture } from '../../moves/capture'
import { FUNCTION_INFO } from '../../moves/functions'
import { toExampleData } from '../../moves/load'
import { LiveCamera, StickFigure } from './StickFigure'

export const MIN_EXAMPLES = 5
export const MAX_EXAMPLES = 10
/** One example: a countdown, then this long. */
export const EXAMPLE_MS = 3000
/** An example fits the backend's 120 frames at 30 fps. */
export const EXAMPLE_FRAMES = 120

const PLACE_NAME: Record<MovePlace, string> = { desktop: 'desktop webcam', mobile: 'phone camera' }
/** The live view's label: the camera's own rate beside the tracking's, so the slow one shows. */
const cameraLabel = (s: TrackingStats) =>
  [
    s.cameraFps ? `Camera ${s.cameraFps} fps` : 'Camera',
    s.fps ? `${s.delegate ? `${s.delegate} ` : ''}tracking ${s.fps} fps` : null,
    s.fps && s.msPerFrame !== null ? `${s.msPerFrame} ms per frame` : null,
  ]
    .filter(Boolean)
    .join(' · ')
const failed = (e: unknown) => (e instanceof Error ? e.message : 'Something went wrong')

export interface ModalProps {
  fn: string
  place: MovePlace
  list: MoveList
  /** What training said about each move (plain-words lines). */
  notes: Record<string, string[]>
  training: boolean
  /** Gestures are on in this tab: recording would fight them for the camera. */
  gesturesOn: boolean
  camera?: Partial<CameraDeps>
  loadExamples: (id: string) => Promise<MoveExampleData[]>
  onCreate: (name: string, examples: MoveExampleData[]) => Promise<MoveSummary>
  onDelete: (id: string) => Promise<void>
  onLink: (id: string | null) => Promise<void>
  onClose: () => void
}

export function MoveModal(p: ModalProps) {
  const { fn, place, list } = p
  const label = FUNCTION_INFO[fn]?.label ?? fn
  const linked = list.links[place]?.[fn] ?? null
  const [pick, setPick] = useState<string | null>(linked)
  const [name, setName] = useState('')
  const [examples, setExamples] = useState<MoveExampleData[]>([])
  /** The take just recorded, playing back until the owner keeps or discards it. */
  const [pending, setPending] = useState<{ example: MoveExampleData; handFrames: number; frames: number } | null>(null)
  const [preview, setPreview] = useState<{ title: string; example: MoveExampleData | null }>({ title: '', example: null })
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const { phase, record, stop, live, stats } = useCapture(p.camera)
  const box = useRef<HTMLDivElement>(null)
  useEffect(() => box.current?.focus(), []) // Escape then reaches this dialog, not Settings
  const stored = list.moves.filter((m) => m.place === place)
  const recording = phase !== 'idle'

  const show = (m: MoveSummary) => {
    setPreview({ title: m.name, example: null })
    p.loadExamples(m.id).then(
      (ex) => setPreview((cur) => (cur.title === m.name ? { title: m.name, example: ex[0] ?? null } : cur)),
      (e: unknown) => setErr(failed(e)),
    )
  }
  useEffect(() => {
    const m = stored.find((s) => s.id === linked)
    if (m) show(m)
    // only the first look: the tab opened on the linked move
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const alsoUsedBy = (id: string) =>
    Object.entries(list.links[place] ?? {})
      .filter(([f, m]) => m === id && f !== fn)
      .map(([f]) => FUNCTION_INFO[f]?.label ?? f)

  const act = async (f: () => Promise<void>) => {
    setBusy(true)
    setErr('')
    try {
      await f()
    } catch (e) {
      setErr(failed(e))
    } finally {
      setBusy(false)
    }
  }

  const take = async () => {
    setErr('')
    setMsg('')
    const r = await record({ countdown: 3, ms: EXAMPLE_MS, max: EXAMPLE_FRAMES })
    if ('cancelled' in r) return
    if ('error' in r) return setErr(r.error)
    const ex = toExampleData(r.frames)
    setPending({ example: ex, handFrames: r.frames.filter((f) => f.hands.length > 0).length, frames: r.frames.length })
    setPreview({ title: 'Your new example', example: ex })
  }
  const keep = () => {
    if (!pending) return
    setExamples((cur) => [...cur, pending.example])
    setPending(null)
  }
  const discard = () => {
    setPending(null)
    setPreview({ title: '', example: null })
  }

  const left = MIN_EXAMPLES - examples.length
  const status =
    typeof phase === 'number'
      ? `Get ready… ${phase}`
      : phase === 'starting'
        ? 'Starting the camera…'
        : phase === 'recording'
          ? 'Recording…'
          : examples.length
            ? `${examples.length} recorded${left > 0 ? ` — ${left} more needed` : ''}`
            : ''

  return (
    <div className="moves-shade">
      <div
        ref={box}
        tabIndex={-1}
        className="moves-modal"
        role="dialog"
        aria-modal="true"
        aria-label={`Move for ${label}`}
        onKeyDown={(e) => {
          if (e.key === 'Escape') {
            e.stopPropagation()
            p.onClose()
          }
        }}
      >
        <div className="hid-head settings-head">
          Desktop move for “{label}”
          <button type="button" className="settings-close" aria-label="Close" onClick={p.onClose}>
            ×
          </button>
        </div>
        <div className="moves-body">
          <div>
            <div className="settings-hint">Stored {place} moves — pick one for this function.</div>
            <div className="moves-list">
              {stored.length === 0 && <div className="settings-hint">None yet: add one below.</div>}
              {stored.map((m) => (
                <div key={m.id} className={m.id === pick ? 'moves-item moves-item-sel' : 'moves-item'} data-testid="stored-move">
                  <input
                    type="radio"
                    name="move"
                    checked={m.id === pick}
                    aria-label={`Pick ${m.name}`}
                    onChange={() => {
                      setPick(m.id)
                      show(m)
                    }}
                  />
                  <div>
                    <b>{m.name}</b>
                    <div className="settings-hint">
                      {m.example_count} examples · {PLACE_NAME[m.place]}
                      {alsoUsedBy(m.id).length > 0 && ` · also used by ${alsoUsedBy(m.id).join(', ')}`}
                    </div>
                    {(p.notes[m.id] ?? []).map((n) => (
                      <div key={n} className="settings-hint settings-warn">
                        {n}
                      </div>
                    ))}
                  </div>
                  <div className="moves-acts">
                    <button type="button" className="settings-ghost" onClick={() => show(m)}>
                      Show
                    </button>
                    <button
                      type="button"
                      className="settings-ghost settings-danger"
                      disabled={busy}
                      onClick={() =>
                        void act(async () => {
                          await p.onDelete(m.id)
                          if (pick === m.id) setPick(null)
                          if (preview.title === m.name) setPreview({ title: '', example: null })
                        })
                      }
                    >
                      Delete
                    </button>
                  </div>
                </div>
              ))}
            </div>
            {p.training && <div className="settings-hint">Checking your moves…</div>}
          </div>

          <div className="moves-rec">
            <b>Add a new move</b>
            <input aria-label="Move name" placeholder="Name, e.g. “Two-arm push left”" maxLength={60} value={name} onChange={(e) => setName(e.target.value)} />
            <div className="settings-hint">
              Stand where you'll use it, press Record example, and do the move when the countdown ends. {MIN_EXAMPLES}–{MAX_EXAMPLES} examples.
              {fn === 'change_workflow' && ' Record pushes both ways, at least 3 each.'}
            </div>
            <div className="moves-recrow">
              <button type="button" disabled={recording || pending !== null || p.gesturesOn || examples.length >= MAX_EXAMPLES} onClick={() => void take()}>
                ● Record example
              </button>
              {recording && (
                <button type="button" onClick={stop}>
                  Stop
                </button>
              )}
              <div className="moves-dots" aria-hidden="true">
                {Array.from({ length: MAX_EXAMPLES }, (_, i) => (
                  <span key={i} className={i < examples.length ? 'moves-dot moves-dot-on' : 'moves-dot'} />
                ))}
              </div>
              <span className="settings-hint" role="status">
                {status}
              </span>
            </div>
            {pending && (
              <div className="moves-recrow">
                <span className="settings-hint">Watch it in the preview, then:</span>
                <button type="button" onClick={keep}>
                  Keep
                </button>
                <button type="button" className="settings-ghost" onClick={discard}>
                  Discard
                </button>
                <span className={pending.handFrames < pending.frames / 2 ? 'settings-hint settings-warn' : 'settings-hint'}>
                  {`Your hand was seen in ${pending.handFrames} of ${pending.frames} frames`}
                  {pending.handFrames < pending.frames / 2 && ': discard it if your hand is part of the move'}
                </span>
              </div>
            )}
            {p.gesturesOn && <div className="settings-hint settings-warn">Stop gestures to record</div>}
            {msg && <div className="settings-hint">{msg}</div>}
            <div>
              <button
                type="button"
                disabled={busy || recording || pending !== null || examples.length < MIN_EXAMPLES || !name.trim()}
                onClick={() =>
                  void act(async () => {
                    const made = await p.onCreate(name.trim(), examples)
                    setPick(made.id)
                    setExamples([])
                    setName('')
                    setMsg(`Saved “${made.name}”`)
                    setPreview({ title: made.name, example: examples[0] ?? null })
                  })
                }
              >
                Save move
              </button>
            </div>
          </div>

          <div className="moves-stage">
            <span className="moves-stage-lab">{recording ? cameraLabel(stats) : preview.title ? `Preview: ${preview.title}` : 'Preview'}</span>
            {recording ? <LiveCamera live={live} /> : <StickFigure example={preview.example} />}
          </div>
          {err && (
            <div className="settings-err" role="alert">
              {err}
            </div>
          )}
        </div>
        <div className="moves-foot">
          {linked && (
            <button type="button" className="settings-ghost settings-danger" disabled={busy} onClick={() => void act(() => p.onLink(null).then(p.onClose))}>
              Unlink
            </button>
          )}
          <span style={{ flex: 1 }} />
          <button type="button" onClick={p.onClose}>
            Cancel
          </button>
          <button type="button" className="settings-pri" disabled={busy || !pick} onClick={() => void act(() => p.onLink(pick).then(p.onClose))}>
            Use selected
          </button>
        </div>
      </div>
    </div>
  )
}
