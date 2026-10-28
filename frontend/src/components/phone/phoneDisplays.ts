import { useEffect, useState } from 'react'
import { useRun } from '../../store/run'
import { useWindows } from '../../store/windows'
import { useWorkflow } from '../../store/workflow'

/** The phone has no cards to click, so a Display node waiting for one of its buttons opens its own window.
 *  Once per wait: a window the owner closed stays closed until the node waits again. */
export function usePhoneDisplays(): void {
  const pending = useRun((s) => s.pendingInput)
  const isDisplay = useWorkflow((s) => s.workflow?.nodes.find((n) => n.id === pending?.nodeId)?.type === 'display')
  const buttons = Array.isArray(pending?.schema.enum)
  useEffect(() => {
    if (pending && isDisplay && buttons) useWindows.getState().openDisplay(pending.nodeId)
  }, [pending]) // eslint-disable-line react-hooks/exhaustive-deps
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
