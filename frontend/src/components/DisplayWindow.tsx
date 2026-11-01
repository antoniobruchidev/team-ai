import { useEffect, useRef, useState } from 'react'
import { api, storageFileUrl } from '../api/client'
import { useRun } from '../store/run'
import { useWindows } from '../store/windows'
import { useWorkflow } from '../store/workflow'
import FloatingWindow from './FloatingWindow'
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

/** The clip value is upstream data: only a plain video file inside a storage folder gets a URL. */
function clipSrc(slug: string, clip: unknown): string | null {
  if (typeof clip !== 'object' || clip === null) return null
  const { storage, path } = clip as { storage?: unknown; path?: unknown }
  if (typeof storage !== 'string' || storage === '' || storage.includes('/')) return null
  if (typeof path !== 'string' || !/\.(mp4|webm)$/i.test(path)) return null
  if (path.startsWith('/') || /[\\\0]/.test(path) || /^[a-z][a-z0-9+.-]*:/i.test(path)) return null
  if (path.split('/').some((seg) => seg === '' || seg === '..' || seg === '.')) return null
  return storageFileUrl(slug, storage, path)
}

interface Shown {
  text: string | null // null: nothing to show yet
  clip?: string | null // the playable URL of the node's `clip` input
  finishedAt: number | null
  error?: string
}

const RETRIES = 5
const RETRY_MS = 200

function DisplayWindow({ slug, nodeId }: { slug: string; nodeId: string }) {
  // the card's fallback: the node's title, else its type's title
  const title = useWorkflow((s) => {
    const node = s.workflow?.nodes.find((n) => n.id === nodeId)
    return node?.title || s.registry.find((t) => t.name === node?.type)?.title || node?.type || nodeId
  })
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
        if (!last || raw === undefined || raw === null) {
          setShown({ text: null, finishedAt: null })
        } else {
          const value = isBlob(raw) ? (await api.blob(last.run_id, raw.$blob)).value : raw
          if (stale) return
          setShown({ text: asMarkdown(value), finishedAt: last.finished_at, clip: clipSrc(slug, last.inputs?.clip) })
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

  const pending = useRun((s) => (s.pendingInput?.nodeId === nodeId ? s.pendingInput : null))
  const provideInput = useRun((s) => s.provideInput)
  const [sendError, setSendError] = useState<string | null>(null)
  const options = Array.isArray(pending?.schema.enum) ? (pending.schema.enum as unknown[]).map(String) : []
  const send = async (label: string) => {
    setSendError(null)
    try {
      await provideInput(label)
    } catch (err) {
      setSendError(err instanceof Error ? err.message : String(err))
    }
  }

  const when = shown?.finishedAt != null ? new Date(shown.finishedAt * 1000).toLocaleString() : undefined
  return (
    <FloatingWindow
      title={title}
      subtitle={when}
      onClose={() => closeDisplay(nodeId)}
      collapse={{ collapsed, marked, onToggle: () => { setCollapsed(!collapsed); setMarked(false) } }}
    >
      {shown?.clip && <video className="dw-clip" src={shown.clip} controls preload="metadata" />}
      {pending && options.length > 0 ? (
        <Markdown text={pending.prompt} />
      ) : shown === null ? null : shown.error ? (
        <p className="insp-muted">Could not load: {shown.error}</p>
      ) : shown.text === null ? (
        <p className="insp-muted">Nothing to show yet: run the workflow.</p>
      ) : (
        <Markdown text={shown.text} />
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

/** Every open Display window; closes those whose node is gone or whose workflow was replaced. */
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
    for (const id of open) if (switched || !ids.has(id)) closeDisplay(id)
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
