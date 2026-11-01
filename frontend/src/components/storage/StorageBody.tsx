import { useState } from 'react'
import { useRun } from '../../store/run'
import { useWorkflow } from '../../store/workflow'
import FloatingWindow from '../FloatingWindow'
import StorageView from './StorageView'

/** The Storage node's card body: its 3 newest files and a count, listed again when a run ends.
 *  "All files" opens the whole folder, filterable, in a window. */
export default function StorageBody({ nodeId, managed }: { nodeId: string; managed: boolean }) {
  const slug = useWorkflow((s) => s.workflow?.slug)
  // run_finished settles the store's status to a terminal value
  const status = useRun((s) => s.status)
  const [all, setAll] = useState(false)
  if (!slug) return null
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
