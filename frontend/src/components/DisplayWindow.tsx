import { useEffect, useRef, useState } from 'react'
import { api, storageFileUrl, storageThumbUrl } from '../api/client'
import { useInView, useQueuedSrc } from '../api/fileQueue'
import { useRun } from '../store/run'
import { useWindows } from '../store/windows'
import { BOX_SEP, findNode, useWorkflow } from '../store/workflow'
import FloatingWindow from './FloatingWindow'
import HtmlFrame from './HtmlFrame'
import Markdown from './Markdown'
import { isBlob, pretty } from './runpanel/format'

/** Markdown for any value: a string as is, anything else as a fenced block of its JSON. */
function asMarkdown(value: unknown): string {
  if (typeof value === 'string') return value
  const body = pretty(value) ?? String(value)
  const longest = Math.max(0, ...(body.match(/`+/g) ?? []).map((r) => r.length))
  const fence = '`'.repeat(Math.max(3, longest + 1))
  return `${fence}json\n${body}\n${fence}`
}

type MediaKind = 'image' | 'audio' | 'video'
interface Media { kind: MediaKind; src: string; thumb: string; group: string }

const KINDS: Record<string, MediaKind> = {
  png: 'image', jpg: 'image', jpeg: 'image', webp: 'image',
  wav: 'audio', mp3: 'audio', ogg: 'audio', m4a: 'audio',
  mp4: 'video', webm: 'video',
}

/** One `{storage, path}` is upstream data: only a plain image, audio or video file inside a storage folder gets a URL. */
function mediaOf(slug: string, item: unknown): Media | null {
  if (typeof item !== 'object' || item === null) return null
  const { storage, path } = item as { storage?: unknown; path?: unknown }
  if (typeof storage !== 'string' || !/^[A-Za-z0-9_-]+$/.test(storage)) return null
  if (typeof path !== 'string') return null
  const ext = /\.([A-Za-z0-9]+)$/.exec(path)?.[1].toLowerCase() ?? ''
  const kind = KINDS[ext]
  if (!kind) return null
  if (path.startsWith('/') || /[\\\0]/.test(path) || /^[a-z][a-z0-9+.-]*:/i.test(path)) return null
  if (path.split('/').some((seg) => seg === '' || seg === '..' || seg === '.')) return null
  return { kind, src: storageFileUrl(slug, storage, path), thumb: storageThumbUrl(slug, storage, path), group: `${slug}/${storage}` }
}

/** The `clip` input: one `{storage, path}` or a list of them; entries that are not safe media are dropped. */
function mediaList(slug: string, clip: unknown): Media[] {
  const items = Array.isArray(clip) ? clip : [clip]
  return items.map((i) => mediaOf(slug, i)).filter((m): m is Media => m !== null)
}

interface Shown {
  text: string | null // null: no markdown (nothing to show yet, unless there is html)
  html?: string | null // the node's `html` input, shown in a sandboxed frame
  media?: Media[] // the node's `clip` input, as viewable or playable files
  finishedAt: number | null
  error?: string
}

/** The small preview, queued behind the canvas data; a click loads the full image. */
function ClipImage({ media }: { media: Media }) {
  const [ref, inView] = useInView<HTMLImageElement>()
  const [full, setFull] = useState(false)
  const { src, done } = useQueuedSrc(media.thumb, media.group, inView, !full)
  return (
    <img
      ref={ref}
      className="dw-clip"
      src={full ? media.src : src}
      alt=""
      title={full ? undefined : 'Click for the full image'}
      onLoad={done}
      onError={done}
      onClick={() => setFull(true)}
    />
  )
}

/** Nothing of the clip downloads until it is played; the poster is the small preview. */
function ClipVideo({ media }: { media: Media }) {
  const [ref, inView] = useInView<HTMLVideoElement>()
  const { src: poster, done } = useQueuedSrc(media.thumb, media.group, inView)
  useEffect(() => {
    if (!poster) return
    const img = new Image()
    img.onload = img.onerror = done
    img.src = poster
  }, [poster, done])
  return <video ref={ref} className="dw-clip" src={media.src} poster={poster} controls preload="none" />
}

interface PickerChoice { id: string; label: string; details: string }

/** The choices a Picker's wait presents (`x-choices`), as text only; null when the wait is not a Picker's. */
function pickerChoices(schema: Record<string, unknown> | undefined): PickerChoice[] | null {
  const raw = schema?.['x-choices']
  if (!Array.isArray(raw)) return null
  return raw.map((c: { id?: unknown; label?: unknown; details?: unknown }) => ({
    id: String(c.id),
    label: String(c.label),
    details: c.details == null ? '' : typeof c.details === 'string' ? c.details : JSON.stringify(c.details),
  }))
}

const RETRIES = 5
const RETRY_MS = 200

function DisplayWindow({ slug, nodeId }: { slug: string; nodeId: string }) {
  // the card's fallback: the node's title, else its type's title
  const title = useWorkflow((s) => {
    const node = findNode(s.workflow, s.openBoxes, nodeId)
    return node?.title || s.registry.find((t) => t.name === node?.type)?.title || node?.type || nodeId
  })
  const isPicker = useWorkflow((s) => findNode(s.workflow, s.openBoxes, nodeId)?.type === 'picker')
  const closeDisplay = useWindows((s) => s.closeDisplay)
  const runId = useRun((s) => s.run?.id)
  const live = useRun((s) => s.nodes[nodeId])
  const doneKey = live?.status === 'done' && runId ? `${runId}:${live.iteration}` : null

  const [shown, setShown] = useState<Shown | null>(null)
  const loaded = useRef(false)
  const [collapsed, setCollapsed] = useState(false)
  const [marked, setMarked] = useState(false) // a new value arrived while collapsed
  const seen = useRef<number | null>(null)

  useEffect(() => {
    const at = shown?.finishedAt ?? null
    if (at !== seen.current && seen.current !== null && collapsed) setMarked(true)
    seen.current = at
  }, [shown?.finishedAt, collapsed])

  // Fetches on open, then once per newly reached done (doneKey changes); leaving done does not refetch.
  useEffect(() => {
    if (doneKey === null && loaded.current) return
    let stale = false
    void (async () => {
      try {
        // node_finished reaches the canvas before the node's io is stored, so the first answer
        // can still be the previous run: retry until it matches the finish we saw
        let last = await api.nodeLastRun(slug, nodeId)
        for (let i = 1; doneKey !== null && i < RETRIES && !stale && `${last?.run_id}:${last?.iteration}` !== doneKey; i++) {
          await new Promise((r) => setTimeout(r, RETRY_MS))
          if (!stale) last = await api.nodeLastRun(slug, nodeId)
        }
        if (stale) return
        const raw = last?.inputs?.markdown
        const rawHtml = last?.inputs?.html
        const has = (v: unknown) => v !== undefined && v !== null
        if (!last || (!has(raw) && !has(rawHtml))) {
          setShown({ text: null, finishedAt: null })
        } else {
          const read = async (v: unknown) => (isBlob(v) ? (await api.blob(last.run_id, v.$blob)).value : v)
          const value = has(raw) ? await read(raw) : null
          const htmlValue = has(rawHtml) ? await read(rawHtml) : null
          if (stale) return
          setShown({
            text: value === null ? null : asMarkdown(value),
            html: typeof htmlValue === 'string' ? htmlValue : null,
            finishedAt: last.finished_at,
            media: mediaList(slug, last.inputs?.clip),
          })
        }
        loaded.current = true
      } catch (err) {
        if (!stale) setShown((prev) => prev?.text != null ? prev : { text: null, finishedAt: null, error: err instanceof Error ? err.message : String(err) })
      }
    })()
    return () => {
      stale = true
    }
  }, [slug, nodeId, doneKey])

  const pending = useRun((s) => s.pendingInputs.find((w) => w.nodeId === nodeId) ?? null)
  const provideInput = useRun((s) => s.provideInput)
  const [sendError, setSendError] = useState<string | null>(null)
  const choices = pickerChoices(pending?.schema)
  const options = choices ? [] : Array.isArray(pending?.schema.enum) ? (pending.schema.enum as unknown[]).map(String) : []
  const send = async (label: string) => {
    setSendError(null)
    try {
      await provideInput(nodeId, label)
    } catch (err) {
      setSendError(err instanceof Error ? err.message : String(err))
    }
  }

  // While the node waits, the take to judge is the waiting run's own `clip`, not the last finished run's.
  const waitingClip = options.length > 0 ? live?.clip : undefined
  const [waitingMedia, setWaitingMedia] = useState<Media[]>([])
  useEffect(() => {
    let stale = false
    void (async () => {
      let clip = waitingClip
      try {
        if (isBlob(clip) && runId) clip = (await api.blob(runId, clip.$blob)).value
      } catch {
        clip = undefined
      }
      if (!stale) setWaitingMedia(clip == null ? [] : mediaList(slug, clip))
    })()
    return () => {
      stale = true
    }
  }, [slug, runId, waitingClip])
  const media = options.length > 0 ? waitingMedia : shown?.media

  // Likewise the page: while waiting it is the waiting run's own `html`, never the last finished run's.
  const waiting = !!pending && (options.length > 0 || !!choices)
  const waitingHtmlRaw = waiting ? live?.html : undefined
  const [waitingHtml, setWaitingHtml] = useState<string | null>(null)
  useEffect(() => {
    let stale = false
    void (async () => {
      let value = waitingHtmlRaw
      try {
        if (isBlob(value) && runId) value = (await api.blob(runId, value.$blob)).value
      } catch {
        value = undefined
      }
      if (!stale) setWaitingHtml(typeof value === 'string' ? value : null)
    })()
    return () => {
      stale = true
    }
  }, [runId, waitingHtmlRaw])
  const html = waiting ? waitingHtml : shown && !shown.error ? shown.html ?? null : null

  const when = shown?.finishedAt != null ? new Date(shown.finishedAt * 1000).toLocaleString() : undefined
  return (
    <FloatingWindow
      title={title}
      subtitle={when}
      onClose={() => closeDisplay(nodeId)}
      collapse={{ collapsed, marked, onToggle: () => { setCollapsed(!collapsed); setMarked(false) } }}
    >
      {media?.map((m, i) =>
        m.kind === 'image' ? <ClipImage key={i} media={m} />
        : m.kind === 'audio' ? <audio key={i} className="dw-audio" src={m.src} controls preload="none" />
        : <ClipVideo key={i} media={m} />,
      )}
      {pending && (options.length > 0 || choices) ? (
        <Markdown text={pending.prompt} />
      ) : shown === null ? null : shown.error ? (
        <p className="insp-muted">Could not load: {shown.error}</p>
      ) : shown.text === null && shown.html == null ? (
        <p className="insp-muted">Nothing to show yet: run the workflow.</p>
      ) : shown.text !== null ? (
        <Markdown text={shown.text} />
      ) : null}
      {html != null && <HtmlFrame html={html} title={title} />}
      {choices && (
        <div className="dw-choices">
          {choices.map((c) => (
            <button key={c.id} type="button" className="dw-choice" onClick={() => send(c.id)}>
              <span className="dw-choice-label">{c.label}</span>
              {c.details && <span className="dw-choice-details">{c.details}</span>}
            </button>
          ))}
        </div>
      )}
      {!pending && isPicker && (
        <p className="insp-muted">
          {live?.status === 'failed' && live.error ? `Nothing to choose: ${live.error}` : 'No choices waiting: run the workflow.'}
        </p>
      )}
      {options.length > 0 && (
        <div className="hid-actions">
          {options.map((o) => (
            <button key={o} type="button" onClick={() => send(o)}>{o}</button>
          ))}
        </div>
      )}
      {sendError && <div className="sf-error">{sendError}</div>}
    </FloatingWindow>
  )
}

/** Every open Display window; closes those whose node (or, inside a box, whose box) is gone or whose
 * workflow was replaced. */
export default function DisplayWindows() {
  const displays = useWindows((s) => s.displays)
  const slug = useWorkflow((s) => s.workflow?.slug)
  const nodeIds = useWorkflow((s) => s.workflow?.nodes.map((n) => n.id).join('\n'))
  const openSlug = useRef(slug)

  useEffect(() => {
    const { displays: open, closeDisplay } = useWindows.getState()
    const ids = new Set(nodeIds ? nodeIds.split('\n') : [])
    const switched = openSlug.current !== slug
    openSlug.current = slug
    for (const id of open) if (switched || !ids.has(id.split(BOX_SEP)[0])) closeDisplay(id)
  }, [slug, nodeIds, displays])

  if (!slug) return null
  return (
    <>
      {displays.map((id) => (
        <DisplayWindow key={`${slug}:${id}`} slug={slug} nodeId={id} />
      ))}
    </>
  )
}
