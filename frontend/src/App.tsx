import { ReactFlowProvider } from '@xyflow/react'
import { useEffect, useRef, useState } from 'react'
import { api } from './api/client'
import Canvas from './components/Canvas'
import Inspector from './components/Inspector'
import Library from './components/Library'
import TopBar from './components/TopBar'
import { useWorkflow } from './store/workflow'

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

  useEffect(() => {
    if (booted.current) return // StrictMode re-runs effects; boot exactly once
    booted.current = true
    const { loadRegistry, open } = useWorkflow.getState()
    loadRegistry()
      .then(resolveSlug)
      .then(open)
      .catch((err: unknown) => setError(err instanceof Error ? err.message : String(err)))
  }, [])

  return (
    <>
      <TopBar />
      <div className="workspace">
        <Library />
        <ReactFlowProvider>
          {error ? <div className="canvas canvas-error">Failed to load: {error}</div> : <Canvas />}
        </ReactFlowProvider>
        <Inspector />
      </div>
      <div className="runpanel">Run panel</div>
    </>
  )
}
