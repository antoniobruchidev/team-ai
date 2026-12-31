import { ReactFlowProvider } from '@xyflow/react'
import { useEffect, useRef, useState } from 'react'
import { ApiError, api, deviceRefusal } from './api/client'
import { openFileGate } from './api/fileQueue'
import Attribution from './components/Attribution'
import DeviceWaiting from './components/DeviceWaiting'
import Canvas from './components/Canvas'
import DisplayWindows from './components/DisplayWindow'
import LimitBanner from './components/LimitBanner'
import HumanInputDialog from './components/HumanInputDialog'
import WriteApprovalDialog from './components/WriteApprovalDialog'
import { LeftoverStorageHost } from './components/storage/LeftoverStorage'
import Inspector from './components/Inspector'
import Library from './components/Library'
import LoginNeeded from './components/LoginNeeded'
import RunPanel from './components/RunPanel'
import Toasts from './components/Toasts'
import TerminalPane from './components/TerminalPane'
import TokenNotice from './components/TokenNotice'
import TopBar from './components/TopBar'
import PhoneView from './components/phone/PhoneView'
import ShellWindows from './components/shell/ShellWindow'
import { useShellAutoLock } from './components/shell/ShellUnlock'
import { usePhone } from './components/phone/usePhone'
import { setDeviceRefusal, useDevice } from './store/device'
import { useOperator } from './store/operator'
import { isLive, useRun } from './store/run'
import { useWorkflow } from './store/workflow'

const FOLLOW_EVERY_MS = 3000
const FILES_AFTER_MS = 8000

/** Loads the run list and attaches to the run the URL names (`?run=`, e.g. from Settings → Webhooks),
 * else re-attaches to a run still in progress (e.g. after a page reload). */
async function restoreRuns(slug: string): Promise<void> {
  const run = useRun.getState()
  await run.loadRuns(slug)
  const params = new URLSearchParams(window.location.search)
  const wanted = params.get('run')
  if (wanted !== null) {
    // a one-time link (a webhook post's run): drop it so a reload follows the newest live run again
    params.delete('run')
    window.history.replaceState(null, '', `${window.location.pathname}?${params}`)
    if (useRun.getState().runs.some((r) => r.id === wanted)) return run.attach(wanted)
  }
  const latest = useRun.getState().runs[0]
  if (latest && isLive(latest.status)) await run.attach(latest.id)
}

async function resolveSlug(): Promise<string> {
  const params = new URLSearchParams(window.location.search)
  const fromUrl = params.get('workflow')
  if (fromUrl) return fromUrl
  const list = await api.workflows()
  const slug =
    typeof list[0]?.slug === 'string' ? list[0].slug : (await api.createWorkflow('untitled')).slug
  params.set('workflow', slug)
  window.history.replaceState(null, '', `${window.location.pathname}?${params}`)
  return slug
}

const reloadPage = () => window.location.reload()

export default function App() {
  const booted = useRef(false)
  const [error, setError] = useState<string | null>(null)
  const [needsLogin, setNeedsLogin] = useState(false)
  const device = useDevice((s) => s.refusal)
  // Until the first request is answered nothing else asks the server anything: a browser without a
  // device cookie would otherwise mint one pending record per parallel request. The answer sets the cookie.
  const [answered, setAnswered] = useState(false)
  const { phone } = usePhone()
  useShellAutoLock()
  const paneOpen = useOperator((s) => s.paneOpen)
  const slug = useWorkflow((s) => s.workflow?.slug)
  const popoutSlug =
    new URLSearchParams(window.location.search).get('pane') === 'terminal'
      ? new URLSearchParams(window.location.search).get('workflow')
      : null

  useEffect(() => {
    if (booted.current) return // StrictMode re-runs effects; boot exactly once
    booted.current = true
    const { loadRegistry, open } = useWorkflow.getState()
    loadRegistry()
      .then(() => setAnswered(true))
      .then(resolveSlug)
      .then(async (slug) => {
        await open(slug)
        await restoreRuns(slug).catch(() => {}) // run history is optional; the editor still works
        openFileGate() // workflow, runs and socket are in: previews may start
      })
      .catch((err: unknown) => {
        setAnswered(true)
        const refusal = deviceRefusal(err)
        if (refusal) setDeviceRefusal(refusal)
        else if (err instanceof ApiError && err.status === 401) setNeedsLogin(true)
        else setError(err instanceof Error ? err.message : String(err))
      })
  }, [])

  useEffect(() => () => useRun.getState().detach(), [])

  // Previews wait for the canvas data, but never forever (an API error must not leave them blank).
  useEffect(() => {
    const t = setTimeout(openFileGate, FILES_AFTER_MS)
    return () => clearTimeout(t)
  }, [])

  // Follow runs started elsewhere (the operator's start_run) once the attached run is finished.
  useEffect(() => {
    if (!slug) return
    const every = setInterval(() => void useRun.getState().follow(slug).catch(() => {}), FOLLOW_EVERY_MS)
    return () => clearInterval(every)
  }, [slug])

  if (!answered) return null
  if (device) return <DeviceWaiting reason={device} onAllowed={reloadPage} />
  if (popoutSlug) return <TerminalPane slug={popoutSlug} popout />

  if (phone && !needsLogin && !error) return <PhoneView />

  return (
    <>
      <TopBar />
      <div className="workspace">
        <Library />
        <div className="canvas-wrap">
          <div className="canvas-notices">
            {!needsLogin && !error && <TokenNotice />}
            <LimitBanner />
          </div>
          <ReactFlowProvider>
            {needsLogin ? (
            <LoginNeeded />
          ) : error ? (
            <div className="canvas canvas-error">Failed to load: {error}</div>
          ) : (
            <Canvas />
            )}
          </ReactFlowProvider>
          {paneOpen && slug && <TerminalPane slug={slug} popout={false} />}
        </div>
        <Inspector />
        <Toasts />
      </div>
      <RunPanel />
      <Attribution />
      <HumanInputDialog />
      <WriteApprovalDialog />
      <DisplayWindows />
      {slug && !needsLogin && !error && <ShellWindows slug={slug} />}
      <LeftoverStorageHost />
    </>
  )
}
