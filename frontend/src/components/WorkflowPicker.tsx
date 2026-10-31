import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { useWindows } from '../store/windows'
import { useWorkflow } from '../store/workflow'
import type { WorkflowListItem } from '../types'
import { deleteWorkflow, exportWorkflow, newWorkflow, openWorkflow, openWorkflowFromDisk, renameWorkflow } from './workflowActions'

const OPEN_EVERY_MS = 5_000
const CLOSED_EVERY_MS = 15_000

const isLive = (w: WorkflowListItem) => w.operator || w.run !== null

/** The workflow name in the top bar: a menu of every workflow, the live ones first. */
export default function WorkflowPicker({
  slug,
  name,
  onPick = openWorkflow,
}: {
  slug: string
  name: string
  onPick?: (slug: string) => void
}) {
  const [open, setOpen] = useState(false)
  const [list, setList] = useState<WorkflowListItem[] | null>(null)
  const [failed, setFailed] = useState(false)
  const ref = useRef<HTMLDivElement>(null)

  const load = useCallback(() => {
    api
      .workflows()
      .then((rows) => {
        setList(rows)
        setFailed(false)
      })
      .catch(() => setFailed(true))
  }, [])

  useEffect(() => {
    load() // on mount, and on opening: the menu shows the state of now, not of the last poll
    const every = setInterval(load, open ? OPEN_EVERY_MS : CLOSED_EVERY_MS)
    return () => clearInterval(every)
  }, [open, load])

  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [open])

  const act = (fn: () => unknown) => () => {
    setOpen(false)
    void fn()
  }

  const rows = list ?? []
  const sorted = [...rows.filter(isLive), ...rows.filter((w) => !isLive(w))]
  const liveElsewhere = rows.filter((w) => w.slug !== slug && isLive(w)).length

  return (
    <div className="wf-picker" ref={ref}>
      <button
        type="button"
        className="wf-picker-button"
        onClick={() => setOpen((o) => !o)}
        aria-haspopup="menu"
        aria-expanded={open}
      >
        <span className="topbar-name">{name || 'Harness Canvas'}</span> ▾
        {liveElsewhere > 0 && <span className="chip chip-live">{liveElsewhere} live</span>}
      </button>
      {open && (
        <div className="wf-picker-list" role="menu">
          {failed && <div className="runs-empty runs-failed">Failed to load workflows</div>}
          {sorted.map((w) => (
            <button
              key={w.slug}
              type="button"
              role="menuitem"
              data-slug={w.slug}
              aria-current={w.slug === slug ? 'true' : undefined}
              className={w.slug === slug ? 'wf-picker-item current' : 'wf-picker-item'}
              onClick={() => {
                setOpen(false)
                if (w.slug !== slug) onPick(w.slug)
              }}
            >
              <span className="wf-picker-name">{w.name}</span>
              {w.operator && (
                <span className="wf-picker-op" title="Operator running">
                  ●
                </span>
              )}
              {w.run && <span className={`pill pill-${w.run}`}>{w.run}</span>}
            </button>
          ))}
          <div className="menu-sep" />
          <button type="button" role="menuitem" className="wf-picker-item" onClick={act(newWorkflow)}>
            New…
          </button>
          <button type="button" role="menuitem" className="wf-picker-item" onClick={act(openWorkflowFromDisk)}>
            Open…
          </button>
          <button
            type="button"
            role="menuitem"
            className="wf-picker-item"
            onClick={act(() => {
              const wf = useWorkflow.getState().workflow
              if (wf) exportWorkflow(wf)
            })}
          >
            Export
          </button>
          <button type="button" role="menuitem" className="wf-picker-item" onClick={act(() => deleteWorkflow(slug))}>
            Delete…
          </button>
          <button type="button" role="menuitem" className="wf-picker-item" onClick={act(() => renameWorkflow(slug))}>
            Rename…
          </button>
          <button
            type="button"
            role="menuitem"
            className="wf-picker-item"
            onClick={act(() => useWindows.getState().setLeftoverOpen(true))}
          >
            Storage…
          </button>
        </div>
      )}
    </div>
  )
}
