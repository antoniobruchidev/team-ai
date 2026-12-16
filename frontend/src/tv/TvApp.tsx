// The TV page: the live canvas of one workflow and its run windows, full screen, view-only.
import { useEffect, useState } from 'react'
import { setReadOnly } from '../api/client'
import DisplayWindows from '../components/DisplayWindow'
import HumanInputDialog from '../components/HumanInputDialog'
import FileWindow from '../components/files/FileWindow'
import type { HandedFile } from '../store/handed'
import { useWindows } from '../store/windows'
import { findNode, useWorkflow } from '../store/workflow'
import { applyTvMessage } from './applyFeed'
import { PROTOCOL_VERSIONS, type TvMessage, type TvStatus } from './protocol'
import type { TvSource } from './sources'
import TvCanvas from './TvCanvas'

/** With no message for this long (keepalives included) the picture dims. */
export const DIM_MS = 25_000

/** What one message does besides the stores: windows, the handed file, and no selection or open box ever. */
function sideEffects(m: TvMessage, slugBefore: string | undefined, setFile: (f: HandedFile | null) => void): void {
  if (m.type === 'file_handed') setFile(m.file as unknown as HandedFile)
  if (m.type === 'snapshot' && m.workflow.slug !== slugBefore) setFile(null)
  if (m.type === 'run_attached') useWindows.setState({ displays: [] })
  if (m.type === 'run_event' && m.event.type === 'node_finished' && m.event.node_id) {
    const { workflow, openBoxes } = useWorkflow.getState()
    if (findNode(workflow, openBoxes, m.event.node_id)?.type === 'display') useWindows.getState().openDisplay(m.event.node_id)
  }
  const w = useWorkflow.getState()
  if (w.selectedId !== null || w.openPath.length) useWorkflow.setState({ selectedId: null, openPath: [] })
}

const BLOCKED = ['keydown', 'keypress', 'keyup', 'beforeinput'] as const
const block = (e: Event) => {
  e.preventDefault()
  e.stopPropagation()
}
const unfocus = (e: FocusEvent) => (e.target as HTMLElement | null)?.blur?.()

/** A TV is a screen, never an input. Besides `pointer-events: none` (tv.css): the page and the windows' layer are
 * inert, no key (a Cast remote's D-pad and OK arrive as keys) reaches anything, nothing keeps focus, and the API
 * client sends no call that is not a read. Returns the undo, for tests. */
function makeInert(): () => void {
  setReadOnly(true)
  let layer = document.getElementById('fw-layer') // where FloatingWindow portals; made now so it is inert from the start
  if (!layer) {
    layer = document.createElement('div')
    layer.id = 'fw-layer'
    document.body.appendChild(layer)
  }
  layer.inert = true
  for (const t of BLOCKED) window.addEventListener(t, block, true)
  window.addEventListener('focusin', unfocus, true)
  return () => {
    setReadOnly(false)
    layer.inert = false
    for (const t of BLOCKED) window.removeEventListener(t, block, true)
    window.removeEventListener('focusin', unfocus, true)
  }
}

function Frame({ text }: { text: string }) {
  return <div className="tv-frame">{text}</div>
}

export default function TvApp({ source, media }: { source: TvSource; media: Map<string, string> }) {
  const [status, setStatus] = useState<TvStatus>('connecting')
  const [dimmed, setDimmed] = useState(false)
  const [changed, setChanged] = useState<string[]>([])
  const [file, setFile] = useState<HandedFile | null>(null)
  const slug = useWorkflow((s) => s.workflow?.slug)
  useEffect(makeInert, [])
  // On the body, so the windows (portalled there) dim with the canvas.
  useEffect(() => {
    document.body.classList.toggle('tv-dimmed', dimmed)
  }, [dimmed])

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined
    const wake = () => {
      clearTimeout(timer)
      setDimmed(false)
      timer = setTimeout(() => setDimmed(true), DIM_MS)
    }
    source.start(
      (m) => {
        wake()
        if (m.type === 'hello') media.clear() // a new feed: the previews of the last one are no use
        else if (!PROTOCOL_VERSIONS.includes(m.v)) return // after a too-old hello, nothing of that feed is drawn
        const slugBefore = useWorkflow.getState().workflow?.slug
        const applied = applyTvMessage(m, media)
        sideEffects(m, slugBefore, setFile)
        if (applied.status) setStatus(applied.status)
        else if (m.type === 'hello') setStatus((s) => (s === 'live' ? s : 'connecting')) // a fresh feed: its snapshot follows
        if (applied.changed?.length) setChanged(applied.changed)
      },
      () => {
        clearTimeout(timer)
        setDimmed(true)
      },
    )
    return () => {
      clearTimeout(timer)
      source.stop()
    }
  }, [source, media])

  const frame =
    status === 'gone' ? 'This workflow is no longer available'
    : status === 'too_old' ? 'Update TeamAI to cast'
    : status === 'connecting' ? 'Connecting…'
    : null
  return (
    <div className="tv-root" inert data-status={dimmed ? 'dimmed' : status}>
      {frame ? (
        <Frame text={frame} />
      ) : (
        <>
          <TvCanvas changed={changed} />
          <DisplayWindows />
          <HumanInputDialog />
          {file && slug && <FileWindow key={file.id} slug={slug} file={file} />}
        </>
      )}
    </div>
  )
}
