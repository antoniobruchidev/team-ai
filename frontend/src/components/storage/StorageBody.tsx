import { useState } from 'react'
import { useRun } from '../../store/run'
import { useWorkflow } from '../../store/workflow'
import FloatingWindow from '../FloatingWindow'
import StorageView from './StorageView'
import VolumeView from './VolumeView'

/** The Storage node's card body: its 3 newest files and a count, listed again when a run ends.
 *  "All files" opens the whole folder, filterable, in a window. */
export default function StorageBody({ nodeId, managed }: { nodeId: string; managed: boolean }) {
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
  if (!slug) return null
  // a folder Storage cannot be a volume (the backend refuses it), so it keeps its file list
  if (managed && usedBy !== null) return <VolumeView slug={slug} nodeId={nodeId} title={usedBy} refreshKey={status} />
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
