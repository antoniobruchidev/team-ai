import { useEffect, useState, type ReactNode } from 'react'
import { DISCONNECTED_NOTE, useOperator } from '../../store/operator'
import { useWorkflow } from '../../store/workflow'
import TerminalPane from '../TerminalPane'
import WorkflowPicker from '../WorkflowPicker'
import Recorder from './Recorder'
import type { PhoneViewName } from './usePhone'

/** The phone layout: the picker on top, the operator's pane full screen and read-only, and a
 *  footer, the recorder unless a render prop replaces it. The prop gets the pane's visible rows and the workflow slug. */
export default function PhoneView({
  setView,
  footer,
}: {
  setView: (v: PhoneViewName) => void
  footer?: (lines: string[], slug: string) => ReactNode
}) {
  const slug = useWorkflow((s) => s.workflow?.slug)
  const name = useWorkflow((s) => s.workflow?.name ?? '')
  const loaded = useOperator((s) => s.status !== null)
  const state = useOperator((s) => s.status?.state ?? 'stopped')
  const error = useOperator((s) => s.error)
  const [lines, setLines] = useState<string[]>([])

  useEffect(() => {
    if (!slug) return
    const { load, startPolling, stopPolling } = useOperator.getState()
    void load(slug)
    startPolling(slug)
    return stopPolling
  }, [slug])

  if (!slug) return <div className="phone-view" />
  const running = state !== 'stopped'
  const canTalk = loaded && running && state !== 'disconnected'

  return (
    <div className="phone-view">
      <div className="phone-top">
        <WorkflowPicker slug={slug} name={name} />
        <button type="button" onClick={() => setView('canvas')}>
          Canvas
        </button>
      </div>
      <div className="phone-pane">
        {!loaded ? (
          <div className="phone-start">
            <span className="opnode-note">Loading…</span>
          </div>
        ) : (
          <>
            {state === 'disconnected' && (
              <div className="phone-notice">
                <div className="opnode-error">{DISCONNECTED_NOTE}</div>
                <button type="button" onClick={() => void useOperator.getState().stop(slug)}>
                  Stop operator
                </button>
              </div>
            )}
            {running ? (
              <TerminalPane slug={slug} popout={false} readOnly fill onScreen={setLines} />
            ) : (
              <div className="phone-start">
                <button type="button" onClick={() => void useOperator.getState().start(slug)}>
                  Start operator
                </button>
                {error && <div className="opnode-error">{error}</div>}
              </div>
            )}
          </>
        )}
      </div>
      <div className="phone-foot">{footer ? footer(lines, slug) : <Recorder slug={slug} running={canTalk} />}</div>
    </div>
  )
}
