import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import '@xyflow/react/dist/style.css'
import '../theme.css'
import './tv.css'
import { openFileGate } from '../api/fileQueue'
import { castSource, directSource, NAMESPACE, type CastReceiverContext, type TvSource } from './sources'
import TvApp from './TvApp'

/** The parts of the Cast receiver framework (loaded by tv.html) the page uses. */
interface CastFramework {
  CastReceiverContext: { getInstance(): CastReceiverContext & { start(options: object): void } }
  system: { MessageType: { STRING: unknown } }
}
const framework = (window as unknown as { cast?: { framework?: CastFramework } }).cast?.framework

const params = new URLSearchParams(location.search)
const base = params.get('base')
const token = params.get('tv')
const media = new Map<string, string>()
let source: TvSource | null = null
let startCast: (() => void) | null = null

if (base && token) {
  // A browser preview (or any host that hands the page its feed in the URL): the scheme follows the page's.
  source = directSource(base, token, location.protocol === 'https:')
} else if (framework) {
  const ctx = framework.CastReceiverContext.getInstance()
  source = castSource(ctx, media)
  startCast = () =>
    ctx.start({ customNamespaces: { [NAMESPACE]: framework.system.MessageType.STRING }, disableIdleTimeout: true })
}

openFileGate() // the TV has no page load to wait for: media may load at once
const root = createRoot(document.getElementById('root')!)
root.render(
  <StrictMode>
    {source ? <TvApp source={source} media={media} /> : <div className="tv-frame">Cast a workflow from the TeamAI app</div>}
  </StrictMode>,
)
startCast?.()
