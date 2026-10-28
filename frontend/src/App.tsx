import { ReactFlowProvider } from '@xyflow/react'
import { useEffect, useRef, useState } from 'react'
import { ApiError, api } from './api/client'
import Canvas from './components/Canvas'
import DisplayWindows from './components/DisplayWindow'
import HumanInputDialog from './components/HumanInputDialog'
import WriteApprovalDialog from './components/WriteApprovalDialog'
import Inspector from './components/Inspector'
import Library from './components/Library'
import LoginNeeded from './components/LoginNeeded'
import RunPanel from './components/RunPanel'
import Toasts from './components/Toasts'
import TerminalPane from './components/TerminalPane'
import TopBar from './components/TopBar'
import PhoneView from './components/phone/PhoneView'
import { usePhone } from './components/phone/usePhone'
import { useOperator } from './store/operator'
import { isLive, useRun } from './store/run'
import { useWorkflow } from './store/workflow'

/** Loads the run list and re-attaches to a run still in progress (e.g. after a page reload). */
async function restoreRuns(slug: string): Promise<void> {
  const run = useRun.getState()
  await run.loadRuns(slug)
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

export default function App() {
  const booted = useRef(false)
  const [error, setError] = useState<string | null>(null)
  const [needsLogin, setNeedsLogin] = useState(false)
  const { phone, view, setView } = usePhone()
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
      .then(resolveSlug)
      .then(async (slug) => {
        await open(slug)
        await restoreRuns(slug).catch(() => {}) // run history is optional; the editor still works
      })
      .catch((err: unknown) => {
        if (err instanceof ApiError && err.status === 401) setNeedsLogin(true)
        else setError(err instanceof Error ? err.message : String(err))
      })
  }, [])

  useEffect(() => () => useRun.getState().detach(), [])

  if (popoutSlug) return <TerminalPane slug={popoutSlug} popout />

  if (phone && view === 'phone' && !needsLogin && !error) return <PhoneView setView={setView} />

  return (
    <>
      {phone && !needsLogin && !error && (
        <button type="button" className="phone-back" onClick={() => setView('phone')}>
          Phone view
        </button>
      )}
      <TopBar />
      <div className="workspace">
        <Library />
        <div className="canvas-wrap">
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
      <HumanInputDialog />
      <WriteApprovalDialog />
      <DisplayWindows />
    </>
  )
}
