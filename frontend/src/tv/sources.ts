// Where the TV page's feed messages come from. The canvas does not know which source feeds it:
// `directSource` opens TeamAI's `/ws/tv` itself; `castSource` takes what the phone sends over the Cast channel.
import { setMediaResolver, setTvData, type MediaResolver } from '../api/client'
import { inlineMediaResolver } from './applyFeed'
import { ChunkJoiner } from './chunks'
import type { TvMessage } from './protocol'
import { directTvData, relayTvData } from './tvData'

export interface TvSource {
  start(onMessage: (m: TvMessage) => void, onClosed: () => void): void
  stop(): void
}

/** The direct feed, which can also take a renewed token mid-cast. */
export interface DirectSource extends TvSource {
  renew(token: string): void
}

/** The Cast channel between the phone and the TV page. */
export const NAMESPACE = 'urn:x-cast:dev.teamai.tv'
/** How long a direct feed has to say hello before it counts as failed. */
export const DIRECT_WAIT_MS = 5000
const BACKOFF_MS = [1000, 2000, 4000, 8000, 15000, 30000]
/** When a direct feed first renews its token: half the lifetime of a token the phone issues (1 h). After that,
 * half of each renewal's `expires_in`. */
export const HALF_LIFE_MS = 30 * 60 * 1000
/** The shortest wait before the next renewal, after a success or a failure. */
const RENEW_RETRY_MIN_MS = 30_000

/** The part of the Cast receiver context this page uses. */
export interface CastReceiverContext {
  addCustomMessageListener(namespace: string, listener: (e: { senderId?: string; data: unknown }) => void): void
  sendCustomMessage(namespace: string, senderId: string | undefined, data: unknown): void
  addEventListener?(type: string, handler: (e: unknown) => void): void
}

const enc = encodeURIComponent
const encPath = (p: string) => p.split('/').map(enc).join('/')

/** Media as the TV routes serve it, authorised by the token in `?tv=`. */
function tvMediaResolver(origin: string, token: () => string): MediaResolver {
  return (kind, _slug, a, b) => {
    const q = `?tv=${enc(token())}`
    if (kind === 'handed') return `${origin}/api/tv/files/${enc(a)}${q}`
    return `${origin}/api/tv/storage/${enc(a)}/${kind === 'thumb' ? 'thumbs' : 'files'}/${encPath(b ?? '')}${q}`
  }
}

function parse(raw: unknown): TvMessage | null {
  try {
    const m = typeof raw === 'string' ? JSON.parse(raw) : raw
    return m && typeof m === 'object' && typeof (m as TvMessage).type === 'string' ? (m as TvMessage) : null
  } catch {
    return null
  }
}

/** Opens `/ws/tv` at `base` (host[:port], no scheme) with a TV token, and reconnects with backoff after a drop
 * (not after `gone`, nor after a refused token: close code 4401 calls `onRefused`, then `onClosed`, and the
 * token is not tried again). A connection that says no hello within DIRECT_WAIT_MS is closed. `secure` is false
 * only in a browser preview over plain http; a Cast device always uses wss and https.
 *
 * The TV renews its own token (POST /api/tv/token/renew), so it keeps going while the phone sleeps: first
 * HALF_LIFE_MS after a hello, then at half of each renewal's lifetime. The open socket keeps its old token; a
 * 4401 on a socket whose token is no longer the current one reconnects at once with the current one, quietly.
 * A refused renewal (401: the token or its 12-hour chain is over) stops renewing; a failed one (network, server) is
 * tried again at half the wait. No renewal comes sooner than RENEW_RETRY_MIN_MS. */
export function directSource(base: string, token: string, secure = true, onRefused?: () => void): DirectSource {
  let current = token
  let ws: WebSocket | null = null
  let handlers: { onMessage: (m: TvMessage) => void; onClosed: () => void } | null = null
  let watchdog: ReturnType<typeof setTimeout> | undefined
  let retry: ReturnType<typeof setTimeout> | undefined
  let attempt = 0
  let gone = false
  let renewal: ReturnType<typeof setTimeout> | undefined
  let renewing = false // a renewal is scheduled or in flight for `current`
  let generation = 0 // bumped by stop and by a token from the phone: a renewal answered after either is dropped

  const scheduleRenewal = (ms: number) => {
    clearTimeout(renewal)
    renewing = true
    const gen = generation
    const from = current
    renewal = setTimeout(async () => {
      let res: Response
      try {
        res = await fetch(`${secure ? 'https' : 'http'}://${base}/api/tv/token/renew`, {
          method: 'POST',
          headers: { Authorization: `Bearer ${from}` },
        })
      } catch {
        if (gen === generation) scheduleRenewal(Math.max(ms / 2, RENEW_RETRY_MIN_MS)) // offline for a moment: sooner
        return
      }
      if (gen !== generation) return
      if (res.status === 401 || res.status === 403) {
        renewing = false // refused: the token's 4401 tells the phone when it runs out
        return
      }
      const body = res.ok ? ((await res.json().catch(() => null)) as { token?: unknown; expires_in?: unknown } | null) : null
      if (gen !== generation) return
      if (!body || typeof body.token !== 'string' || typeof body.expires_in !== 'number') {
        return scheduleRenewal(Math.max(ms / 2, RENEW_RETRY_MIN_MS)) // a server error: try again sooner
      }
      current = body.token // media, TvData and the next reconnect read it; the open socket keeps going
      // near the chain's end (12 h after the phone's cast) expires_in shrinks: never sooner than the floor,
      // and once the chain is over the renewal's 401 stops it
      scheduleRenewal(Math.max((body.expires_in * 1000) / 2, RENEW_RETRY_MIN_MS))
    }, ms)
  }
  const stopRenewal = () => {
    generation++
    clearTimeout(renewal)
    renewing = false
  }

  const connect = () => {
    if (!handlers) return
    const opened = current
    const sock = new WebSocket(`${secure ? 'wss' : 'ws'}://${base}/ws/tv?tv=${enc(opened)}&media=url`)
    ws = sock
    watchdog = setTimeout(() => sock.close(), DIRECT_WAIT_MS)
    sock.onmessage = (e: MessageEvent) => {
      const m = parse(e.data)
      if (!m || ws !== sock) return
      if (m.type === 'hello') {
        clearTimeout(watchdog)
        attempt = 0
        if (!renewing) scheduleRenewal(HALF_LIFE_MS)
      }
      if (m.type === 'gone') gone = true
      handlers?.onMessage(m)
    }
    sock.onclose = (e: CloseEvent) => {
      if (ws !== sock) return
      clearTimeout(watchdog)
      ws = null
      if (e?.code === 4401 && opened !== current && handlers) return connect() // a token we have since renewed
      const refused = e?.code === 4401
      if (refused && handlers) onRefused?.()
      handlers?.onClosed()
      if (!handlers || gone || refused) return
      retry = setTimeout(connect, BACKOFF_MS[Math.min(attempt++, BACKOFF_MS.length - 1)])
    }
  }

  return {
    start(onMessage, onClosed) {
      handlers = { onMessage, onClosed }
      gone = false
      attempt = 0
      const origin = `${secure ? 'https' : 'http'}://${base}`
      setMediaResolver(tvMediaResolver(origin, () => current))
      setTvData(directTvData(origin, () => current))
      connect()
    },
    stop() {
      handlers = null
      stopRenewal()
      clearTimeout(watchdog)
      clearTimeout(retry)
      const sock = ws
      ws = null
      sock?.close()
      setMediaResolver(null)
      setTvData(null)
    },
    renew(next) {
      current = next
      stopRenewal()
      if (handlers) scheduleRenewal(HALF_LIFE_MS)
    },
  }
}

/** Feed messages the phone relays over the Cast channel (in chunks), and the phone's control messages
 * (taken with or without their `v`; the ones this page sends always carry `v: 1`):
 * `direct` hands the feed to a `directSource` (reporting `direct_failed` if it says no hello in time, and
 * `direct_refused` if TeamAI refuses its token),
 * `relay` goes back to the relayed feed, `token` renews the direct feed's token. `media` is the map
 * relayed previews are kept in, the same one the page applies messages with. Listens from creation, so
 * nothing the phone sends before `start` is lost. */
export function castSource(ctx: CastReceiverContext, media: Map<string, string> = new Map()): TvSource {
  const joiner = new ChunkJoiner()
  const early: { senderId?: string; data: unknown }[] = []
  let handlers: { onMessage: (m: TvMessage) => void; onClosed: () => void } | null = null
  let direct: DirectSource | null = null
  let sender: string | undefined

  const reply = (m: object) => ctx.sendCustomMessage(NAMESPACE, sender, JSON.stringify(m))
  const relay = relayTvData()
  const inlineMedia = () => {
    setMediaResolver(inlineMediaResolver(media))
    setTvData(relay)
  }
  const stopDirect = () => {
    if (!direct) return
    direct.stop()
    direct = null
    inlineMedia()
  }
  const startDirect = (base: string, token: string) => {
    stopDirect()
    let greeted = false
    let refused = false
    const d = directSource(base, token, true, () => {
      if (direct !== d) return
      refused = true
      reply({ type: 'direct_refused', v: 1 }) // the phone issues a fresh token, or moves to the relay
    })
    direct = d
    d.start(
      (m) => {
        if (m.type === 'hello') greeted = true
        handlers?.onMessage(m)
      },
      () => {
        if (direct !== d) return
        if (greeted || refused) return handlers?.onClosed()
        stopDirect()
        reply({ type: 'direct_failed', v: 1 })
      },
    )
  }

  const handle = (e: { senderId?: string; data: unknown }) => {
    if (e.senderId) sender = e.senderId
    const whole = joiner.push(typeof e.data === 'string' ? e.data : JSON.stringify(e.data))
    if (whole === null) return
    const m = parse(whole) as (TvMessage | { type: 'direct'; base?: unknown; token?: unknown } | { type: 'relay' } | { type: 'token'; token?: unknown }) | null
    if (!m) return
    switch (m.type) {
      case 'direct':
        if (typeof m.base === 'string' && typeof m.token === 'string') startDirect(m.base, m.token)
        return
      case 'relay':
        stopDirect()
        return
      case 'token':
        if (typeof m.token === 'string') direct?.renew(m.token)
        return
    }
    if (direct) return // while direct, a relayed message would mix two feeds
    relay.apply(m)
    handlers?.onMessage(m)
  }

  ctx.addCustomMessageListener(NAMESPACE, (e) => (handlers ? handle(e) : early.push(e)))
  ctx.addEventListener?.('senderdisconnected', () => {
    if (!direct) handlers?.onClosed()
  })

  return {
    start(onMessage, onClosed) {
      handlers = { onMessage, onClosed }
      inlineMedia()
      for (const e of early.splice(0)) handle(e)
    },
    stop() {
      handlers = null
      stopDirect()
      setMediaResolver(null)
      setTvData(null)
    },
  }
}
