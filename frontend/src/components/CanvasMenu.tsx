import { useRef } from 'react'
import { isBox } from '../store/flow'
import { useWindows } from '../store/windows'
import { useWorkflow } from '../store/workflow'
import { useClamped, useDismiss } from './menuHooks'
import { deleteWorkflow, exportWorkflow, newWorkflow, openWorkflowFromDisk, renameWorkflow } from './workflowActions'

/** Right-click (long-press on a phone) menu: the workflow's commands, and the block's when one was hit.
 * `selection`: the nodes selected on the canvas; two or more can be grouped into a box. */
export default function CanvasMenu({
  x,
  y,
  nodeId,
  selection = [],
  onClose,
}: {
  x: number
  y: number
  nodeId: string | null
  selection?: string[]
  onClose: () => void
}) {
  const ref = useRef<HTMLDivElement>(null)
  useDismiss(ref, onClose)
  const pos = useClamped(ref, x, y)
  const node = useWorkflow((s) => s.workflow?.nodes.find((n) => n.id === nodeId))
  const blockOk = !!node && node.type !== 'goal' && node.type !== 'operator'
  const box = useWorkflow((s) => !!node && isBox(node, s.registry.find((t) => t.name === node.type)))

  const run = (fn: () => unknown) => () => {
    onClose()
    void fn()
  }

  return (
    <div className="edge-menu canvas-menu" role="menu" ref={ref} style={pos}>
      <div className="menu-label">Workflow</div>
      <button type="button" role="menuitem" onClick={run(newWorkflow)}>
        New…
      </button>
      <button type="button" role="menuitem" onClick={run(openWorkflowFromDisk)}>
        Open…
      </button>
      <button
        type="button"
        role="menuitem"
        onClick={run(() => {
          const wf = useWorkflow.getState().workflow
          if (wf) exportWorkflow(wf)
        })}
      >
        Export
      </button>
      <button
        type="button"
        role="menuitem"
        onClick={run(() => {
          const wf = useWorkflow.getState().workflow
          if (wf) return deleteWorkflow(wf.slug)
        })}
      >
        Delete…
      </button>
      <button
        type="button"
        role="menuitem"
        onClick={run(() => {
          const wf = useWorkflow.getState().workflow
          if (wf) return renameWorkflow(wf.slug)
        })}
      >
        Rename…
      </button>
      <button type="button" role="menuitem" onClick={run(() => useWindows.getState().setLeftoverOpen(true))}>
        Storage…
      </button>
      <div className="menu-sep" />
      <div className="menu-label">{node ? node.title || node.type : 'Block'}</div>
      <button
        type="button"
        role="menuitem"
        disabled={!blockOk}
        onClick={run(() => useWorkflow.getState().duplicateNode(nodeId!))}
      >
        Duplicate
      </button>
      <button
        type="button"
        role="menuitem"
        disabled={!blockOk}
        onClick={run(() => useWorkflow.getState().removeNode(nodeId!))}
      >
        Remove from canvas
      </button>
      {selection.length >= 2 && (
        <button type="button" role="menuitem" onClick={run(() => useWorkflow.getState().group(selection))}>
          Group
        </button>
      )}
      {box && (
        <button type="button" role="menuitem" onClick={run(() => useWorkflow.getState().ungroup(nodeId!))}>
          Ungroup
        </button>
      )}
    </div>
  )
}
