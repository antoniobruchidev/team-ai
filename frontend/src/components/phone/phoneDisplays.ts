import { useEffect, useRef, useState } from 'react'
import { useRun, type PendingInput } from '../../store/run'
import { useWindows } from '../../store/windows'
import { findNode, useWorkflow } from '../../store/workflow'

/** The phone has no cards to click, so a Display node waiting for one of its buttons opens its own window.
 *  Once per wait: a window the owner closed stays closed until the node waits again. */
const wf = () => useWorkflow.getState().workflow
const boxes = () => useWorkflow.getState().openBoxes

export function usePhoneDisplays(): void {
  const pendingInputs = useRun((s) => s.pendingInputs)
  const opened = useRef(new Set<PendingInput>())
  useEffect(() => {
    for (const w of pendingInputs) {
      if (opened.current.has(w)) continue
      opened.current.add(w)
      if (Array.isArray(w.schema.enum) && ['display', 'picker'].includes(findNode(wf(), boxes(), w.nodeId)?.type ?? '')) {
        useWindows.getState().openDisplay(w.nodeId)
      }
    }
  }, [pendingInputs]) // eslint-disable-line react-hooks/exhaustive-deps
}

/** A ref for the phone's top bar: its height goes to --phone-top-h, which the floating-window layer starts below. */
export function useTopHeight(): (el: HTMLElement | null) => void {
  const [el, setEl] = useState<HTMLElement | null>(null)
  useEffect(() => {
    if (!el) return
    const root = document.documentElement.style
    const put = () => root.setProperty('--phone-top-h', `${el.offsetHeight}px`)
    put()
    const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(put)
    ro?.observe(el)
    return () => {
      ro?.disconnect()
      root.removeProperty('--phone-top-h')
    }
  }, [el])
  return setEl
}
