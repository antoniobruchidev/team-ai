import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import '@xyflow/react/dist/style.css'
import '../theme.css'
import './tv.css'
import { openFileGate } from '../api/fileQueue'
import { directSource, previewLink, startCastReceiver, type CastFramework, type TvSource } from './sources'
import TvApp from './TvApp'

const framework = (window as unknown as { cast?: { framework?: CastFramework } }).cast?.framework

const preview = previewLink(location.hash)
const media = new Map<string, string>()
let source: TvSource | null = null

if (preview) {
  // A browser preview (or any host that hands the page its feed in the URL): the scheme follows the page's.
  source = directSource(preview.base, preview.token, location.protocol === 'https:')
} else if (framework) {
  source = startCastReceiver(framework, media)
}

// Opening another preview link in the same tab changes only the #, which doesn't load the page again.
window.addEventListener('hashchange', () => location.reload())

openFileGate() // the TV has no page load to wait for: media may load at once
const root = createRoot(document.getElementById('root')!)
root.render(
  <StrictMode>
    {source ? <TvApp source={source} media={media} /> : <div className="tv-frame">Cast a workflow from the TeamAI app</div>}
  </StrictMode>,
)
