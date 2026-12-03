import { useEffect, useState } from 'react'
import { api } from '../../api/client'
import { useRun } from '../../store/run'
import { useWorkflow } from '../../store/workflow'
import FloatingWindow from '../FloatingWindow'
import StorageView from './StorageView'
import VolumeView from './VolumeView'

/** The Storage node's card body: its 3 newest files and a count, listed again when a run ends.
 *  "All files" opens the whole folder, filterable, in a window. A managed Storage holding a container's
 *  data (wired into a Docker service, or still holding it after the wire went) shows that data instead. */
export type ServerFolderRef = { server: string; folder: string }

/** A Storage on a server folder has no file list here: the backend's file routes refuse it. */
export function ServerFolderLine({ server, folder }: ServerFolderRef) {
  return (
    <div className="storage">
      {server && folder ? `On ${server}: ${folder} · read-only` : "Choose a server folder in the node's settings."}
    </div>
  )
}

export default function StorageBody({ nodeId, managed, serverFolder }: { nodeId: string; managed: boolean; serverFolder?: ServerFolderRef }) {
  const slug = useWorkflow((s) => s.workflow?.slug)
  // run_finished settles the store's status to a terminal value
  const status = useRun((s) => s.status)
  const [all, setAll] = useState(false)
  // a Storage wired into a Docker service's input is that container's data volume, not a folder of files
  const usedBy = useWorkflow((s) => {
    const wf = s.workflow
    const dock = wf?.nodes?.filter((n) => n.type === 'docker_service') ?? []
    const edge = wf?.edges?.find((e) => e.source === nodeId && dock.some((n) => n.id === e.target))
    return dock.find((n) => n.id === edge?.target)?.title ?? null
  })
  // A managed Storage no longer wired into Docker may still hold its container's data: the canvas then
  // asks to delete it first, so it is shown, with Delete data, while the volume route has it.
  const [heldData, setHeldData] = useState<boolean | undefined>(undefined)
  const probe = !!slug && managed && usedBy === null
  useEffect(() => {
    if (!probe || !slug) return
    let cancelled = false
    api.storageVolume(slug, nodeId).then(
      () => { if (!cancelled) setHeldData(true) },
      () => { if (!cancelled) setHeldData(false) })
    return () => { cancelled = true }
  }, [probe, slug, nodeId, status])
  if (!slug) return null
  if (serverFolder) return <ServerFolderLine {...serverFolder} />
  const live = status === 'running' || status === 'waiting' || status === 'paused' || status === 'serving'
  // a folder Storage cannot be a volume (the backend refuses it), so it keeps its file list
  if (managed && usedBy !== null)
    return <VolumeView slug={slug} nodeId={nodeId} title={usedBy} refreshKey={status} live={live} />
  if (probe && heldData === undefined) return null // asked once, before any file list is fetched
  if (probe && heldData)
    return <VolumeView slug={slug} nodeId={nodeId} title={null} refreshKey={status} live={live}
                       onGone={() => setHeldData(false)} />
  return (
    <>
      <StorageView slug={slug} nodeId={nodeId} managed={managed} limit={3} refreshKey={status} />
      <div className="storage nodrag">
        <button type="button" onClick={() => setAll(true)}>All files</button>
      </div>
      {all && (
        <FloatingWindow title="Files" className="storage-window" onClose={() => setAll(false)}>
          <StorageView slug={slug} nodeId={nodeId} managed={managed} refreshKey={status} />
        </FloatingWindow>
      )}
    </>
  )
}
