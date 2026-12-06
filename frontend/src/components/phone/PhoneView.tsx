import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { api } from '../../api/client'
import Attribution from '../Attribution'
import DogsBadge from '../DogsBadge'
import { DISCONNECTED_NOTE, useOperator } from '../../store/operator'
import { useWorkflow } from '../../store/workflow'
import DisplayWindows from '../DisplayWindow'
import TerminalPane from '../TerminalPane'
import WorkflowPicker from '../WorkflowPicker'
import ShellWindows from '../shell/ShellWindow'
import { LeftoverStorageHost } from '../storage/LeftoverStorage'
import Choices from './Choices'
import DisplayButton from './DisplayButton'
import { parseMenu } from './menu'
import { usePhoneDisplays, useTopHeight } from './phoneDisplays'
import Replies from './Replies'
import StorageButton from './StorageButton'
import Recorder from './Recorder'

const NO_LINES: string[] = []

/** The phone layout: the picker on top, the operator's pane full screen and read-only, and a
 *  footer, the recorder unless a render prop replaces it. The prop gets the pane's visible rows and the workflow slug. */
export default function PhoneView({
  footer,
}: {
  footer?: (lines: string[], slug: string) => ReactNode
}) {
  const slug = useWorkflow((s) => s.workflow?.slug)
  const name = useWorkflow((s) => s.workflow?.name ?? '')
  const loaded = useOperator((s) => s.status !== null)
  const state = useOperator((s) => s.status?.state ?? 'stopped')
  const error = useOperator((s) => s.error)
  // The screen is kept with the slug it came from, so a switch never shows the old menu.
  const [screen, setScreen] = useState<{ slug: string; lines: string[] }>()
  const [listening, setListening] = useState(false)
  const [recording, setRecording] = useState(false)
  const [slot, setSlot] = useState<HTMLElement | null>(null)
  const topRef = useTopHeight()
  usePhoneDisplays()

  useEffect(() => {
    if (!slug) return
    const { load, startPolling, stopPolling } = useOperator.getState()
    void load(slug)
    startPolling(slug)
    return stopPolling
  }, [slug])

  if (!slug) return <div className="phone-view" />
  const lines = screen?.slug === slug ? screen.lines : NO_LINES
  const running = state !== 'stopped'
  const canTalk = loaded && running && state !== 'disconnected'

  return (
    <div className="phone-view">
      <div className="phone-top" ref={topRef}>
        <WorkflowPicker slug={slug} name={name} />
        <DisplayButton />
        <StorageButton />
        <DogsBadge follow />
      </div>
      <ShellWindows slug={slug} />
      <Replies slug={slug} slot={slot} disabled={recording} onListening={setListening} />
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
              <TerminalPane key={slug} slug={slug} popout={false} readOnly fill onScreen={(l) => setScreen({ slug, lines: l })} />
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
      <div className="phone-foot">
        {listening ? (
          <div className="reply-slot" ref={setSlot} />
        ) : footer ? (
          footer(lines, slug)
        ) : (
          <PhoneFooter key={slug} slug={slug} lines={lines} running={canTalk} onBusy={setRecording} />
        )}
      </div>
      <Attribution />
      <DisplayWindows />
      <LeftoverStorageHost />
    </div>
  )
}

/** The default footer: the choice buttons while a menu is on screen, otherwise the recorder.
 *  Say it keeps one Recorder mounted until its send finishes or is dropped, even after Esc clears the menu. */
export function PhoneFooter({
  slug,
  lines,
  running,
  onBusy,
}: {
  slug: string
  lines: string[]
  running: boolean
  /** True while the recorder is recording, reviewing or sending. */
  onBusy?: (busy: boolean) => void
}) {
  const hasMenus = useOperator((s) => s.status?.has_menus !== false)
  const [sayIt, setSayIt] = useState(false)
  const [sent, setSent] = useState('')
  const latest = useRef(lines)
  useEffect(() => {
    latest.current = lines
  })
  // Compare menus by content, so the screen's 150 ms ticks do not rebuild the buttons.
  const sig = JSON.stringify(parseMenu(lines))
  const menu = useMemo(() => JSON.parse(sig) as ReturnType<typeof parseMenu>, [sig])

  const scope = `${slug}|${running}`
  const [seenScope, setSeenScope] = useState(scope)
  if (seenScope !== scope) {
    setSeenScope(scope)
    setSayIt(false)
    setSent('')
  }

  useEffect(() => {
    if (!sent) return
    const id = setTimeout(() => setSent(''), 4000)
    return () => clearTimeout(id)
  }, [sent])

  if (menu && hasMenus && running && !sayIt) {
    return (
      <>
        {sent && <div className="rec-hint">{sent}</div>}
        <Choices slug={slug} choices={menu} onSayIt={() => setSayIt(true)} />
      </>
    )
  }
  return (
    <Recorder
      slug={slug}
      running={running}
      onBusy={onBusy}
      // Esc only closes a menu that is still on screen when Send is tapped.
      before={sayIt ? async () => { if (parseMenu(latest.current)) await api.sendKey(slug, 'esc') } : undefined}
      onDone={(note) => {
        setSayIt(false)
        setSent(note ?? '')
      }}
      onCancel={sayIt ? () => setSayIt(false) : undefined}
    />
  )
}
