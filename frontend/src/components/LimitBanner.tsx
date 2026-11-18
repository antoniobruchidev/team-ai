import { useEffect } from 'react'
import { useLimits } from '../store/limits'
import { useRunPanel } from '../store/runpanel'
import { useWorkflow } from '../store/workflow'

/** Warns about a workflow that can spend money with no budget and no ceiling. Not dismissable. */
export default function LimitBanner() {
  const slug = useWorkflow((s) => s.workflow?.slug)
  const revision = useWorkflow((s) => s.revision) // a saved workflow may have gained paid nodes
  const limits = useLimits((s) => (s.slug === slug ? s.limits : null))
  const open = useRunPanel((s) => s.open)

  useEffect(() => {
    if (slug) void useLimits.getState().load(slug)
  }, [slug, revision])

  if (!limits || limits.budget_usd !== null || limits.ceiling_usd !== null || limits.paid_nodes.length === 0) {
    return null
  }
  return (
    <div className="limit-banner" role="status">
      <span>This workflow has paid nodes and no spending limit.</span>
      <button type="button" onClick={() => open('History')}>
        Set a limit
      </button>
    </div>
  )
}
