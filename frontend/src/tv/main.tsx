import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import '@xyflow/react/dist/style.css'
import '../theme.css'
import './tv.css'
import { openFileGate } from '../api/fileQueue'
import { directSource, startCastReceiver, type CastFramework, type TvSource } from './sources'
import TvApp from './TvApp'

const framework = (window as unknown as { cast?: { framework?: CastFramework } }).cast?.framework

const params = new URLSearchParams(location.search)
const base = params.get('base')
const token = params.get('tv')
const media = new Map<string, string>()
let source: TvSource | null = null

if (base && token) {
  // A browser preview (or any host that hands the page its feed in the URL): the scheme follows the page's.
  source = directSource(base, token, location.protocol === 'https:')
} else if (framework) {
  source = startCastReceiver(framework, media)
}

openFileGate() // the TV has no page load to wait for: media may load at once
const root = createRoot(document.getElementById('root')!)
root.render(
  <StrictMode>
    {source ? <TvApp source={source} media={media} /> : <div className="tv-frame">Cast a workflow from the TeamAI app</div>}
  </StrictMode>,
)
