import { useRun } from '../../store/run'
import { useWorkflow } from '../../store/workflow'
import StorageView from './StorageView'

/** The Storage node's card body: its 3 newest files and a count, listed again when a run ends. */
export default function StorageBody({ nodeId, managed }: { nodeId: string; managed: boolean }) {
  const slug = useWorkflow((s) => s.workflow?.slug)
  // run_finished settles the store's status to a terminal value
  const status = useRun((s) => s.status)
  if (!slug) return null
  return <StorageView slug={slug} nodeId={nodeId} managed={managed} limit={3} refreshKey={status} />
}
