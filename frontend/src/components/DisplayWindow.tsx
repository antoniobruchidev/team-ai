import { useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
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

interface Shown {
  text: string | null // null: nothing to show yet
  finishedAt: number | null
}

function DisplayWindow({ slug, nodeId }: { slug: string; nodeId: string }) {
  const title = useWorkflow((s) => s.workflow?.nodes.find((n) => n.id === nodeId)?.title) ?? nodeId
  const closeDisplay = useWindows((s) => s.closeDisplay)
  const runId = useRun((s) => s.run?.id)
  const live = useRun((s) => s.nodes[nodeId])
  const doneKey = live?.status === 'done' && runId ? `${runId}:${live.iteration}` : null

  const [shown, setShown] = useState<Shown | null>(null)

  // doneKey only changes when this node finishes a new (run, iteration), so this fetches once per finish
  useEffect(() => {
    let stale = false
    void (async () => {
      try {
        const last = await api.nodeLastRun(slug, nodeId)
        const raw = last?.inputs?.markdown
        if (!last || raw === undefined || raw === null) {
          if (!stale) setShown({ text: null, finishedAt: null })
          return
        }
        const value = isBlob(raw) ? (await api.blob(last.run_id, raw.$blob)).value : raw
        if (!stale) setShown({ text: asMarkdown(value), finishedAt: last.finished_at })
      } catch {
        // keep what is shown; the next run finishing refetches
      }
    })()
    return () => {
      stale = true
    }
  }, [slug, nodeId, doneKey])

  const when = shown?.finishedAt != null ? new Date(shown.finishedAt * 1000).toLocaleString() : undefined
  return (
    <FloatingWindow title={title} subtitle={when} onClose={() => closeDisplay(nodeId)}>
      {shown === null ? null : shown.text === null ? (
        <p className="insp-muted">Nothing to show yet: run the workflow.</p>
      ) : (
        <Markdown text={shown.text} />
      )}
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
