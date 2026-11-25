import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { movesApi, type MoveExampleData, type MoveList, type MovePlace } from '../../api/client'
import type { CameraDeps } from '../../gestures/useCameraGestures'
import { readBrowserInfo, type BrowserInfo } from '../../moves/browserInfo'
import { useCapture } from '../../moves/capture'
import { FUNCTION_INFO } from '../../moves/functions'
import { toBodyFrames, toExampleData } from '../../moves/load'
import { createMoveMatcher } from '../../moves/matcher'
import { reportLines } from '../../moves/report'
import { useGestureSession } from '../../store/gestureSession'
import { MoveModal } from './MoveModal'

const PLACES: MovePlace[] = ['desktop', 'mobile']
const IDLE_MS = 30_000
const IDLE_FRAMES = 900
const failed = (e: unknown) => (e instanceof Error ? e.message : 'Something went wrong')

function BrowserLine() {
  const [info, setInfo] = useState<BrowserInfo | null>(null)
  const last = useGestureSession((s) => s.last)
  useEffect(() => {
    let dead = false
    void readBrowserInfo().then((i) => dead || setInfo(i))
    return () => {
      dead = true
    }
  }, [])
  if (!info) return null
  const gpu = info.webgpu.available
    ? `available${info.webgpu.detail ? ` (${info.webgpu.detail})` : ''}`
    : `not available${info.webgpu.detail ? ` (${info.webgpu.detail})` : ''}`
  const session = last
    ? [last.delegate, last.fps > 0 ? `${last.fps} fps` : null, last.msPerFrame !== null ? `${last.msPerFrame} ms per frame` : null].filter(Boolean).join(' · ')
    : 'no session yet'
  return (
    <div className="settings-hint" data-testid="this-browser">
      This browser: WebGL {info.webgl} · WebGPU {gpu} · last session: {session}
    </div>
  )
}

function IdleRow({ list, camera, gesturesOn, onChanged }: { list: MoveList; camera?: Partial<CameraDeps>; gesturesOn: boolean; onChanged: () => Promise<void> }) {
  const { phase, record, stop } = useCapture(camera)
  const [err, setErr] = useState('')
  const has = list.idle.desktop
  const recording = phase !== 'idle'
  const save = async (example: MoveExampleData | null) => {
    try {
      await movesApi.setIdle('desktop', example)
      await onChanged()
    } catch (e) {
      setErr(failed(e))
    }
  }
  const take = async () => {
    setErr('')
    const r = await record({ countdown: 3, ms: IDLE_MS, max: IDLE_FRAMES })
    if ('cancelled' in r) return
    if ('error' in r) return setErr(r.error)
    await save(toExampleData(r.frames))
  }
  const status =
    typeof phase === 'number' ? `Get ready… ${phase}` : phase === 'starting' ? 'Starting the camera…' : phase === 'recording' ? 'Recording 30 s of ordinary movement…' : ''
  return (
    <div className="moves-idle">
      <div>
        <b>Ordinary movement</b>
        <div className="settings-hint">
          Record 30 s of how you normally sit and move. It cuts down moves firing by accident.
          {!has && ' Strongly recommended.'}
        </div>
        <div className="settings-hint">{has ? 'Recorded for Desktop.' : 'Not recorded yet for Desktop.'}</div>
      </div>
      <div className="moves-cell">
        <button type="button" disabled={recording || gesturesOn} onClick={() => void take()}>
          Record ordinary movement
        </button>
        {recording && (
          <button type="button" onClick={stop}>
            Stop
          </button>
        )}
        {has && !recording && (
          <button type="button" className="settings-ghost settings-danger" onClick={() => void save(null)}>
            Remove
          </button>
        )}
        {gesturesOn && <span className="settings-hint settings-warn">Stop gestures to record</span>}
        <span className="settings-hint" role="status">
          {status}
        </span>
      </div>
      {err && (
        <div className="settings-err" role="alert">
          {err}
        </div>
      )}
    </div>
  )
}

export function MovesTab({ camera }: { camera?: Partial<CameraDeps> }) {
  const [list, setList] = useState<MoveList | null>(null)
  const [err, setErr] = useState('')
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState<{ fn: string; place: MovePlace } | null>(null)
  const [notes, setNotes] = useState<Record<string, string[]>>({})
  const [training, setTraining] = useState(false)
  const [trainFailed, setTrainFailed] = useState(false)
  const [idleVersion, setIdleVersion] = useState(0)
  const gesturesOn = useGestureSession((s) => s.on)
  const examples = useRef(new Map<string, MoveExampleData[]>())
  const listRef = useRef<MoveList | null>(null)

  const refresh = useCallback(async () => {
    const l = await movesApi.list()
    listRef.current = l
    setList(l)
  }, [])
  useEffect(() => {
    refresh().catch((e: unknown) => setErr(failed(e)))
  }, [refresh])

  const loadExamples = useCallback(async (id: string) => {
    const hit = examples.current.get(id)
    if (hit) return hit
    const got = (await movesApi.get(id)).examples
    examples.current.set(id, got)
    return got
  }, [])

  // Training: after paint, when the tab opens and after each save, delete or ordinary-movement
  // change (not after a link). It runs on the main thread, so "Checking your moves…" shows first.
  const key = useMemo(() => (list ? `${list.moves.map((m) => m.id).join(',')}|${list.idle.desktop}|${list.idle.mobile}|${idleVersion}` : ''), [list, idleVersion])
  useEffect(() => {
    const now = listRef.current
    if (!now) return
    let dead = false
    setTraining(true)
    setTrainFailed(false)
    let h: ReturnType<typeof setTimeout> | undefined
    const run = async () => {
      try {
        const next: Record<string, string[]> = {}
        for (const place of PLACES) {
          const ms = now.moves.filter((m) => m.place === place)
          if (!ms.length) continue
          const full = await Promise.all(ms.map((m) => loadExamples(m.id)))
          const idle = now.idle[place] ? await movesApi.idle(place) : null
          if (dead) return
          const matcher = createMoveMatcher(
            ms.map((m, i) => ({ id: m.id, examples: full[i].map(toBodyFrames) })),
            idle ? toBodyFrames(idle) : null,
          )
          for (const r of matcher.report()) next[r.moveId] = reportLines(r)
        }
        if (!dead) setNotes(next)
      } catch {
        if (!dead) {
          setNotes({})
          setTrainFailed(true)
        }
      } finally {
        if (!dead) setTraining(false)
      }
    }
    // after paint, so "Checking your moves…" shows before the main thread is busy
    const raf = requestAnimationFrame(() => {
      h = setTimeout(() => void run(), 0)
    })
    return () => {
      dead = true
      cancelAnimationFrame(raf)
      clearTimeout(h)
    }
  }, [key, loadExamples])

  // Deleting or unlinking Pause or Resume while gestures run: the backend sends the running
  // session a stop that says why (the canvas shows "Gestures stopped: set Pause and Resume ...").
  const onDelete = async (id: string) => {
    await movesApi.remove(id)
    examples.current.delete(id)
    await refresh()
  }
  const onLink = async (place: MovePlace, fn: string, id: string | null) => {
    await movesApi.link(place, fn, id)
    await refresh()
  }

  if (err && !list) return <div className="settings-err" role="alert">{err}</div>
  if (!list) return <div className="settings-hint">Loading…</div>

  const q = query.trim().toLowerCase()
  const fns = list.functions.filter(({ id }) => {
    const i = FUNCTION_INFO[id]
    return !q || `${i?.label ?? id} ${i?.description ?? ''}`.toLowerCase().includes(q)
  })
  const unready = !list.links.desktop?.pause || !list.links.desktop?.resume
  const nameOf = (place: MovePlace, id: string | undefined) => (id ? list.moves.find((m) => m.id === id && m.place === place)?.name : undefined)

  return (
    <div className="settings-panel">
      {unready && (
        <div className="settings-err" role="alert">
          Gestures need a Pause and a Resume move before they can start.
        </div>
      )}
      <div className="settings-toolbar">
        <input type="search" aria-label="Search functions" placeholder="Search functions…" value={query} onChange={(e) => setQuery(e.target.value)} />
        <span className="settings-hint">Each function can have one move per place.</span>
      </div>
      {training && <div className="settings-hint">Checking your moves…</div>}
      {trainFailed && !training && <div className="settings-err">Couldn't check your moves</div>}
      {err && <div className="settings-err" role="alert">{err}</div>}
      <div className="settings-scroll">
        <table className="settings-table moves-table">
          <thead>
            <tr>
              <th>Function</th>
              <th>Desktop (webcam)</th>
              <th>Mobile app (phone camera)</th>
            </tr>
          </thead>
          <tbody>
            {fns.map(({ id: f, kind }) => {
              const info = FUNCTION_INFO[f]
              const desk = nameOf('desktop', list.links.desktop?.[f])
              const mob = nameOf('mobile', list.links.mobile?.[f])
              const deskId = list.links.desktop?.[f]
              return (
                <tr key={f} data-testid="function-row" data-fn={f}>
                  <td className="moves-fn">
                    <b>
                      {info?.label ?? f}
                      <span className="settings-chip">{kind}</span>
                    </b>
                    <span className="settings-hint">{info?.description}</span>
                  </td>
                  <td>
                    <div className="moves-cell">
                      {desk ? <span>{desk}</span> : <span className="moves-none">not set</span>}
                      <button type="button" className="settings-ghost" onClick={() => setOpen({ fn: f, place: 'desktop' })}>
                        {desk ? 'Change' : 'Set'}
                      </button>
                      <button type="button" className="settings-ghost" disabled={!desk} onClick={() => setOpen({ fn: f, place: 'desktop' })}>
                        Show
                      </button>
                    </div>
                    {deskId && (notes[deskId] ?? []).map((n) => (
                      <div key={n} className="settings-hint settings-warn">
                        {n}
                      </div>
                    ))}
                  </td>
                  <td>
                    <div className="moves-cell">
                      {mob ? <span>{mob}</span> : <span className="moves-none">not set</span>}
                      <button type="button" className="settings-ghost" disabled>
                        {mob ? 'Change' : 'Set'}
                      </button>
                      <button type="button" className="settings-ghost" disabled>
                        Show
                      </button>
                      <span className="settings-hint">needs the mobile app</span>
                    </div>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      <IdleRow
        list={list}
        camera={camera}
        gesturesOn={gesturesOn}
        onChanged={async () => {
          setIdleVersion((v) => v + 1)
          await refresh()
        }}
      />
      <div className="settings-hint">Ordinary movement for the Mobile app: needs the mobile app.</div>
      <BrowserLine />
      {open && (
        <MoveModal
          fn={open.fn}
          place={open.place}
          list={list}
          notes={notes}
          training={training}
          gesturesOn={gesturesOn}
          camera={camera}
          loadExamples={loadExamples}
          onCreate={async (name, ex) => {
            const made = await movesApi.create(name, open.place, ex)
            await refresh()
            return made
          }}
          onDelete={onDelete}
          onLink={(id) => onLink(open.place, open.fn, id)}
          onClose={() => setOpen(null)}
        />
      )}
    </div>
  )
}
