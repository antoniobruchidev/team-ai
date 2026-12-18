import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { api, handedFileUrl, setMediaResolver, storageFileUrl, storageThumbUrl } from '../api/client'
import { encodeChunks } from './chunks'
import type { TvMessage } from './protocol'
import { previewLink, castSource, DIRECT_WAIT_MS, directSource, HALF_LIFE_MS, NAMESPACE, startCastReceiver, type CastFramework, type CastReceiverContext } from './sources'

class FakeSocket {
  static all: FakeSocket[] = []
  onopen: (() => void) | null = null
  onmessage: ((e: { data: string }) => void) | null = null
  onclose: ((e: { code: number }) => void) | null = null
  onerror: (() => void) | null = null
  closed = false
  url: string
  constructor(url: string) {
    this.url = url
    FakeSocket.all.push(this)
  }
  close() {
    if (this.closed) return
    this.closed = true
    this.onclose?.({ code: 1000 })
  }
  feed(m: Record<string, unknown>) {
    this.onmessage?.({ data: JSON.stringify(m) })
  }
  drop(code = 1006) {
    this.closed = true
    this.onclose?.({ code })
  }
}
const last = () => FakeSocket.all.at(-1)!

beforeEach(() => {
  FakeSocket.all = []
  vi.useFakeTimers()
  vi.stubGlobal('WebSocket', FakeSocket)
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  setMediaResolver(null)
})

test('directSource opens the TV feed over wss and resolves media to the TV routes', () => {
  const src = directSource('tv.example:8443', 't/1')
  src.start(() => {}, () => {})
  expect(last().url).toBe('wss://tv.example:8443/ws/tv?tv=t%2F1&media=url')
  expect(storageThumbUrl('wf', 'store_1', 'a b/c.png')).toBe('https://tv.example:8443/api/tv/storage/store_1/thumbs/a%20b/c.png?tv=t%2F1')
  expect(storageFileUrl('wf', 'store_1', 'c.mp4')).toBe('https://tv.example:8443/api/tv/storage/store_1/files/c.mp4?tv=t%2F1')
  expect(handedFileUrl('wf', 'f1')).toBe('https://tv.example:8443/api/tv/files/f1?tv=t%2F1')
  src.stop()
})

test('directSource in a plain-http preview uses ws and http', () => {
  const src = directSource('localhost:7440', 'tok', false)
  src.start(() => {}, () => {})
  expect(last().url).toBe('ws://localhost:7440/ws/tv?tv=tok&media=url')
  expect(handedFileUrl('wf', 'f1')).toBe('http://localhost:7440/api/tv/files/f1?tv=tok')
  src.stop()
})

test('directSource delivers feed messages and reconnects with backoff after a drop', () => {
  const got: TvMessage[] = []
  const closed = vi.fn()
  const src = directSource('h', 'tok')
  src.start((m) => got.push(m), closed)
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  expect(got.map((m) => m.type)).toEqual(['hello'])
  last().drop()
  expect(closed).toHaveBeenCalledTimes(1)
  expect(FakeSocket.all).toHaveLength(1)
  vi.advanceTimersByTime(1000)
  expect(FakeSocket.all).toHaveLength(2)
  last().drop()
  vi.advanceTimersByTime(1000)
  expect(FakeSocket.all).toHaveLength(2) // the second wait is longer
  vi.advanceTimersByTime(1000)
  expect(FakeSocket.all).toHaveLength(3)
  src.stop()
  vi.advanceTimersByTime(60_000)
  expect(FakeSocket.all).toHaveLength(3)
})

test('directSource calls onClosed when no hello arrives within DIRECT_WAIT_MS', () => {
  const closed = vi.fn()
  const src = directSource('h', 'tok')
  src.start(() => {}, closed)
  vi.advanceTimersByTime(DIRECT_WAIT_MS - 1)
  expect(closed).not.toHaveBeenCalled()
  vi.advanceTimersByTime(1)
  expect(closed).toHaveBeenCalledTimes(1)
  expect(FakeSocket.all[0].closed).toBe(true)
  src.stop()
})

test('directSource does not reconnect after the workflow is gone', () => {
  const src = directSource('h', 'tok')
  src.start(() => {}, () => {})
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  last().feed({ type: 'gone', v: 1 })
  last().drop(4404)
  vi.advanceTimersByTime(60_000)
  expect(FakeSocket.all).toHaveLength(1)
  src.stop()
})

test('directSource stops on a refused token (4401) and says so, without retrying it', () => {
  const closed = vi.fn()
  const refused = vi.fn()
  const src = directSource('h', 'tok', true, refused)
  src.start(() => {}, closed)
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  last().drop(4401)
  expect(refused).toHaveBeenCalledTimes(1)
  expect(closed).toHaveBeenCalledTimes(1)
  vi.advanceTimersByTime(60_000)
  expect(FakeSocket.all).toHaveLength(1)
  src.stop()
})

function fakeCast() {
  let listener: ((e: { senderId?: string; data: unknown }) => void) | null = null
  const sent: { ns: string; sender: string | undefined; data: unknown }[] = []
  const ctx: CastReceiverContext = {
    addCustomMessageListener: (ns, cb) => {
      expect(ns).toBe(NAMESPACE)
      listener = cb
    },
    sendCustomMessage: (ns, sender, data) => sent.push({ ns, sender, data }),
  }
  const phone = (data: string) => listener!({ senderId: 'phone-1', data })
  return { ctx, sent, phone }
}

test('castSource sends direct_failed to the phone when the direct feed never says hello', () => {
  const { ctx, sent, phone } = fakeCast()
  const src = castSource(ctx)
  src.start(() => {}, () => {})
  phone(JSON.stringify({ type: 'direct', base: 'h', token: 'tok' }))
  expect(last().url).toBe('wss://h/ws/tv?tv=tok&media=url')
  vi.advanceTimersByTime(DIRECT_WAIT_MS)
  expect(sent).toEqual([{ ns: NAMESPACE, sender: 'phone-1', data: '{"type":"direct_failed","v":1}' }])
  vi.advanceTimersByTime(60_000)
  expect(FakeSocket.all).toHaveLength(1) // it gave up on direct
  src.stop()
})

test.each([true, false])('castSource tells the phone direct_refused on 4401 (greeted first: %s) and reconnects no more', (greeted) => {
  const { ctx, sent, phone } = fakeCast()
  const src = castSource(ctx)
  src.start(() => {}, () => {})
  phone(JSON.stringify({ type: 'direct', base: 'h', token: 'tok' }))
  if (greeted) last().feed({ type: 'hello', v: 1, slug: 'a' })
  last().drop(4401)
  expect(sent.map((s) => s.data)).toEqual(['{"type":"direct_refused","v":1}'])
  vi.advanceTimersByTime(60_000)
  expect(FakeSocket.all).toHaveLength(1)
  phone(JSON.stringify({ type: 'direct', v: 1, base: 'h', token: 'tok2' })) // the phone's fresh token
  expect(last().url).toBe('wss://h/ws/tv?tv=tok2&media=url')
  src.stop()
})

test('castSource in direct mode forwards the feed and renews its token', () => {
  const { ctx, sent, phone } = fakeCast()
  const got: string[] = []
  const src = castSource(ctx)
  src.start((m) => got.push(m.type), () => {})
  phone(JSON.stringify({ type: 'direct', v: 1, base: 'h', token: 'tok' })) // with or without v
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  vi.advanceTimersByTime(DIRECT_WAIT_MS)
  expect(sent).toEqual([])
  expect(got).toEqual(['hello'])
  phone(JSON.stringify({ type: 'token', v: 1, token: 'tok2' }))
  expect(handedFileUrl('wf', 'f1')).toBe('https://h/api/tv/files/f1?tv=tok2')
  last().drop()
  vi.advanceTimersByTime(1000)
  expect(last().url).toBe('wss://h/ws/tv?tv=tok2&media=url')
  src.stop()
})

test('castSource joins relayed chunks and resolves media from the inline map', () => {
  const { ctx, phone } = fakeCast()
  const got: TvMessage[] = []
  const media = new Map<string, string>()
  const src = castSource(ctx, media)
  src.start((m) => got.push(m), () => {})
  const snapshot = JSON.stringify({ type: 'hello', v: 1, slug: 'x'.repeat(150) })
  for (const p of encodeChunks(snapshot, 'm1', 50).reverse()) phone(p)
  phone(JSON.stringify({ type: 'keepalive', v: 1 }))
  expect(got.map((m) => m.type)).toEqual(['hello', 'keepalive'])
  media.set('file:f1', 'data:text/plain;base64,aGk=')
  expect(handedFileUrl('wf', 'f1')).toBe('data:text/plain;base64,aGk=')
  src.stop()
})

test('castSource queues phone messages that arrive before it starts', () => {
  const { ctx, phone } = fakeCast()
  const got: string[] = []
  const src = castSource(ctx)
  phone(JSON.stringify({ type: 'keepalive', v: 1 }))
  src.start((m) => got.push(m.type), () => {})
  expect(got).toEqual(['keepalive'])
  src.stop()
})

test("directSource reads a Display's last run and blobs from the TV routes", async () => {
  const fetch = vi.fn(async () => new Response('{"value":"v"}', { status: 200 }))
  vi.stubGlobal('fetch', fetch)
  const src = directSource('h', 'tok')
  src.start(() => {}, () => {})
  await api.nodeLastRun('wf', 'd1')
  expect(fetch).toHaveBeenLastCalledWith('https://h/api/tv/nodes/d1/last-run?tv=tok')
  expect(await api.blob('r1', 'b1')).toEqual({ value: 'v' })
  expect(fetch).toHaveBeenLastCalledWith('https://h/api/tv/runs/r1/blobs/b1?tv=tok')
  src.stop()
  await api.blob('r1', 'b1')
  expect(fetch).toHaveBeenLastCalledWith('/api/runs/r1/blobs/b1', expect.anything())
})

// --- a direct-mode TV renews its own token ---------------------------------------------------

function renewals(...replies: (Response | Error)[]) {
  const fetch = vi.fn(async (_url: string, _init?: RequestInit) => {
    const next = replies.shift() ?? new Response('', { status: 401 })
    if (next instanceof Error) throw next
    return next
  })
  vi.stubGlobal('fetch', fetch)
  return fetch
}
const renewed = (token: string, expiresIn = 3600) =>
  new Response(JSON.stringify({ token, expires_in: expiresIn }), { status: 200 })
const renewCall = (token: string) => [
  'https://h/api/tv/token/renew',
  expect.objectContaining({ method: 'POST', headers: { Authorization: `Bearer ${token}` } }),
]

test('HALF_LIFE_MS is half an hour', () => {
  expect(HALF_LIFE_MS).toBe(30 * 60 * 1000)
})

test('directSource renews its token at half its life after hello, without reopening the socket', async () => {
  const fetch = renewals(renewed('tok2', 600), renewed('tok3'))
  const src = directSource('h', 'tok')
  src.start(() => {}, () => {})
  await vi.advanceTimersByTimeAsync(DIRECT_WAIT_MS - 1)
  expect(fetch).not.toHaveBeenCalled() // no hello yet: nothing scheduled
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  await vi.advanceTimersByTimeAsync(HALF_LIFE_MS - 1)
  expect(fetch).not.toHaveBeenCalled()
  await vi.advanceTimersByTimeAsync(1)
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(fetch).toHaveBeenLastCalledWith(...renewCall('tok'))
  expect(handedFileUrl('wf', 'f1')).toBe('https://h/api/tv/files/f1?tv=tok2')
  expect(FakeSocket.all).toHaveLength(1)
  expect(FakeSocket.all[0].closed).toBe(false)
  await vi.advanceTimersByTimeAsync(300_000) // then half of each reply's expires_in
  expect(fetch).toHaveBeenCalledTimes(2)
  expect(fetch).toHaveBeenLastCalledWith(...renewCall('tok2'))
  expect(handedFileUrl('wf', 'f1')).toBe('https://h/api/tv/files/f1?tv=tok3')
  src.stop()
  await vi.advanceTimersByTimeAsync(4 * HALF_LIFE_MS)
  expect(fetch).toHaveBeenCalledTimes(2) // stopped: no more renewals
})

test('a reconnect hello on the same token does not push the renewal back', async () => {
  const fetch = renewals(renewed('tok2'))
  const src = directSource('h', 'tok')
  src.start(() => {}, () => {})
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  await vi.advanceTimersByTimeAsync(HALF_LIFE_MS - 2000)
  last().drop()
  await vi.advanceTimersByTimeAsync(1000)
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  await vi.advanceTimersByTimeAsync(1000)
  expect(fetch).toHaveBeenCalledTimes(1)
  src.stop()
})

test('a refused renewal does nothing more; a failed one is tried again sooner', async () => {
  const fetch = renewals(new Response('', { status: 401 }))
  const src = directSource('h', 'tok')
  src.start(() => {}, () => {})
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  await vi.advanceTimersByTimeAsync(HALF_LIFE_MS)
  expect(fetch).toHaveBeenCalledTimes(1)
  await vi.advanceTimersByTimeAsync(4 * HALF_LIFE_MS)
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(handedFileUrl('wf', 'f1')).toBe('https://h/api/tv/files/f1?tv=tok')
  src.stop()

  const flaky = renewals(new Error('offline'), renewed('tok2'))
  const again = directSource('h', 'tok')
  again.start(() => {}, () => {})
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  await vi.advanceTimersByTimeAsync(HALF_LIFE_MS)
  expect(flaky).toHaveBeenCalledTimes(1)
  await vi.advanceTimersByTimeAsync(HALF_LIFE_MS / 2)
  expect(flaky).toHaveBeenCalledTimes(2)
  expect(handedFileUrl('wf', 'f1')).toBe('https://h/api/tv/files/f1?tv=tok2')
  again.stop()
})

test('castSource: a 4401 on the socket of a renewed-from token reconnects quietly with the new token', async () => {
  renewals(renewed('tok2'))
  const { ctx, sent, phone } = fakeCast()
  const closed = vi.fn()
  const src = castSource(ctx)
  src.start(() => {}, closed)
  phone(JSON.stringify({ type: 'direct', v: 1, base: 'h', token: 'tok' }))
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  await vi.advanceTimersByTimeAsync(HALF_LIFE_MS)
  expect(FakeSocket.all).toHaveLength(1)
  last().drop(4401) // the old token expired (or its chain was renewed by the phone)
  expect(FakeSocket.all).toHaveLength(2)
  expect(last().url).toBe('wss://h/ws/tv?tv=tok2&media=url')
  expect(sent).toEqual([])
  expect(closed).not.toHaveBeenCalled()
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  last().drop(4401) // now the current token is refused: that is a refusal
  expect(sent.map((s) => s.data)).toEqual(['{"type":"direct_refused","v":1}'])
  await vi.advanceTimersByTimeAsync(60_000)
  expect(FakeSocket.all).toHaveLength(2)
  src.stop()
})

test("castSource: the phone's token message replaces the token and restarts the renewal timer", async () => {
  const fetch = renewals(renewed('tok3'))
  const { ctx, phone } = fakeCast()
  const src = castSource(ctx)
  src.start(() => {}, () => {})
  phone(JSON.stringify({ type: 'direct', v: 1, base: 'h', token: 'tok' }))
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  await vi.advanceTimersByTimeAsync(HALF_LIFE_MS - 1000)
  phone(JSON.stringify({ type: 'token', v: 1, token: 'tok2' }))
  await vi.advanceTimersByTimeAsync(1000)
  expect(fetch).not.toHaveBeenCalled()
  await vi.advanceTimersByTimeAsync(HALF_LIFE_MS - 1000)
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(fetch).toHaveBeenLastCalledWith(...renewCall('tok2'))
  phone(JSON.stringify({ type: 'relay', v: 1 })) // back to the relay: the direct feed's timer stops
  await vi.advanceTimersByTimeAsync(4 * HALF_LIFE_MS)
  expect(fetch).toHaveBeenCalledTimes(1)
  src.stop()
})

test('near the end of the chain a short expires_in waits at least 30 s, and the closing 401 stops renewing', async () => {
  const fetch = renewals(renewed('tok2', 600), renewed('tok3', 40), new Response('', { status: 401 }))
  const src = directSource('h', 'tok')
  src.start(() => {}, () => {})
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  await vi.advanceTimersByTimeAsync(HALF_LIFE_MS)
  expect(fetch).toHaveBeenCalledTimes(1)
  await vi.advanceTimersByTimeAsync(300_000) // half of 600 s
  expect(fetch).toHaveBeenCalledTimes(2)
  await vi.advanceTimersByTimeAsync(20_000) // half of 40 s would be now: too soon
  expect(fetch).toHaveBeenCalledTimes(2)
  await vi.advanceTimersByTimeAsync(10_000)
  expect(fetch).toHaveBeenCalledTimes(3)
  expect(fetch).toHaveBeenLastCalledWith(...renewCall('tok3'))
  await vi.advanceTimersByTimeAsync(4 * HALF_LIFE_MS) // the chain is over: no more tries
  expect(fetch).toHaveBeenCalledTimes(3)
  src.stop()
})

test('a token from the phone after a refusal reconnects at once (the revoke beat the token message)', () => {
  const refused = vi.fn()
  const src = directSource('h', 'tok', true, refused)
  src.start(() => {}, () => {})
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  last().drop(4401)
  expect(refused).toHaveBeenCalledTimes(1)
  expect(FakeSocket.all).toHaveLength(1)
  src.renew('tok2')
  expect(FakeSocket.all).toHaveLength(2)
  expect(last().url).toBe('wss://h/ws/tv?tv=tok2&media=url')
  src.renew('tok3') // the socket is open: the token is only kept for later
  expect(FakeSocket.all).toHaveLength(2)
  src.stop()
})

test('a token from the phone does not reopen a feed whose workflow is gone', () => {
  const src = directSource('h', 'tok')
  src.start(() => {}, () => {})
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  last().feed({ type: 'gone', v: 1 })
  last().drop(4404)
  src.renew('tok2')
  expect(FakeSocket.all).toHaveLength(1)
  src.stop()
})

test.each([404, 400, 410])('a renewal answered %i is final', async (status) => {
  const fetch = renewals(new Response('', { status }), renewed('never'))
  const src = directSource('h', 'tok')
  src.start(() => {}, () => {})
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  await vi.advanceTimersByTimeAsync(HALF_LIFE_MS)
  expect(fetch).toHaveBeenCalledTimes(1)
  await vi.advanceTimersByTimeAsync(HALF_LIFE_MS)
  expect(fetch).toHaveBeenCalledTimes(1)
  src.stop()
})

test.each([408, 429, 500, 503])('a renewal answered %i is tried again sooner', async (status) => {
  const fetch = renewals(new Response('', { status }), renewed('tok2'))
  const src = directSource('h', 'tok')
  src.start(() => {}, () => {})
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  await vi.advanceTimersByTimeAsync(HALF_LIFE_MS)
  expect(fetch).toHaveBeenCalledTimes(1)
  await vi.advanceTimersByTimeAsync(HALF_LIFE_MS / 2)
  expect(fetch).toHaveBeenCalledTimes(2)
  expect(handedFileUrl('wf', 'f1')).toBe('https://h/api/tv/files/f1?tv=tok2')
  src.stop()
})

test("failed renewals stop once the token's known expiry has passed", async () => {
  const fetch = vi.fn(async () => {
    throw new Error('offline')
  })
  vi.stubGlobal('fetch', fetch)
  const src = directSource('h', 'tok') // the phone's token: about an hour
  src.start(() => {}, () => {})
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  await vi.advanceTimersByTimeAsync(2 * HALF_LIFE_MS - 1)
  const tries = fetch.mock.calls.length
  expect(tries).toBeGreaterThan(2)
  await vi.advanceTimersByTimeAsync(4 * HALF_LIFE_MS)
  expect(fetch.mock.calls.length).toBeLessThanOrEqual(tries + 1) // at most one more, before the hour is up
  const settled = fetch.mock.calls.length
  await vi.advanceTimersByTimeAsync(4 * HALF_LIFE_MS)
  expect(fetch.mock.calls.length).toBe(settled)
  src.stop()
})

test('a renewed token resets the known expiry from its expires_in', async () => {
  const fetch = vi.fn(async (_url: string) => (fetch.mock.calls.length === 1 ? renewed('tok2', 7200) : Promise.reject(new Error('offline'))))
  vi.stubGlobal('fetch', fetch)
  const src = directSource('h', 'tok')
  src.start(() => {}, () => {})
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  await vi.advanceTimersByTimeAsync(HALF_LIFE_MS) // renewed: tok2 lives two hours from here
  await vi.advanceTimersByTimeAsync(2 * HALF_LIFE_MS) // past the phone token's hour, before tok2's end
  const before = fetch.mock.calls.length
  expect(before).toBeGreaterThanOrEqual(2)
  await vi.advanceTimersByTimeAsync(HALF_LIFE_MS)
  expect(fetch.mock.calls.length).toBeGreaterThan(before) // still trying: tok2 has not expired
  src.stop()
})

test('the renewal timer stops when the workflow is gone or the token is refused', async () => {
  const fetch = renewals(renewed('x'), renewed('y'))
  const src = directSource('h', 'tok')
  src.start(() => {}, () => {})
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  last().feed({ type: 'gone', v: 1 })
  await vi.advanceTimersByTimeAsync(2 * HALF_LIFE_MS)
  expect(fetch).not.toHaveBeenCalled()
  src.stop()

  const again = directSource('h', 'tok', true, () => {})
  again.start(() => {}, () => {})
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  last().drop(4401)
  await vi.advanceTimersByTimeAsync(2 * HALF_LIFE_MS)
  expect(fetch).not.toHaveBeenCalled()
  again.stop()
})

test('castSource sends direct_refused once per direct cast, even when the token after it is refused too', () => {
  const { ctx, sent, phone } = fakeCast()
  const src = castSource(ctx)
  src.start(() => {}, () => {})
  phone(JSON.stringify({ type: 'direct', v: 1, base: 'h', token: 'A' }))
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  last().drop(4401) // the phone's revoke of A beat its token message
  expect(sent.map((s) => s.data)).toEqual(['{"type":"direct_refused","v":1}'])
  phone(JSON.stringify({ type: 'token', v: 1, token: 'B' }))
  expect(last().url).toBe('wss://h/ws/tv?tv=B&media=url')
  last().drop(4401) // B is revoked too, before any hello
  expect(sent).toHaveLength(1)
  phone(JSON.stringify({ type: 'direct', v: 1, base: 'h', token: 'C' })) // a new direct cast starts afresh
  last().drop(4401)
  expect(sent).toHaveLength(2)
  src.stop()
})

test('castSource: a phone token that leads to a hello lets a later refusal be reported again', () => {
  const { ctx, sent, phone } = fakeCast()
  const src = castSource(ctx)
  src.start(() => {}, () => {})
  phone(JSON.stringify({ type: 'direct', v: 1, base: 'h', token: 'A' }))
  last().feed({ type: 'hello', v: 1, slug: 'a' })
  last().drop(4401)
  phone(JSON.stringify({ type: 'token', v: 1, token: 'B' }))
  last().feed({ type: 'hello', v: 1, slug: 'a' }) // B works
  last().drop(4401) // and is later refused for real
  expect(sent.map((s) => s.data)).toEqual(['{"type":"direct_refused","v":1}', '{"type":"direct_refused","v":1}'])
  src.stop()
})

/** The receiver framework's own rule: a listener added before `start` creates its namespace as JSON, and a
 * `start` that then names it STRING throws, so the TV never tells the phone it is ready. */
function strictFramework() {
  const types = new Map<string, string>()
  let started = false
  let listener: ((e: { senderId?: string; data: unknown }) => void) | null = null
  const ctx = {
    addCustomMessageListener(ns: string, cb: (e: { senderId?: string; data: unknown }) => void) {
      if (!types.has(ns)) {
        if (started) throw new Error('New namespaces can not be requested after start has been called')
        types.set(ns, 'JSON')
      }
      listener = cb
    },
    sendCustomMessage: vi.fn(),
    start(options: { customNamespaces?: Record<string, string> }) {
      for (const [ns, type] of Object.entries(options.customNamespaces ?? {})) {
        if (types.has(ns) && types.get(ns) !== type) throw new Error('Invalid messageType for the namespace')
        types.set(ns, type)
      }
      started = true
    },
  }
  const framework: CastFramework = {
    CastReceiverContext: { getInstance: () => ctx },
    system: { MessageType: { STRING: 'STRING' } },
  }
  return { framework, ctx, types, phone: (data: string) => listener!({ senderId: 'phone-1', data }) }
}

test('startCastReceiver starts the framework with the namespace as STRING and still hears the phone', () => {
  const { framework, types, phone } = strictFramework()
  const src = startCastReceiver(framework, new Map())
  expect(types.get(NAMESPACE)).toBe('STRING')
  const got: unknown[] = []
  src.start((m) => got.push(m), () => {})
  phone(JSON.stringify({ type: 'relay', v: 1 }))
  phone(encodeChunks(JSON.stringify({ type: 'hello', v: 1, slug: 'a' }), 'x')[0])
  expect(got).toEqual([{ type: 'hello', v: 1, slug: 'a' }])
  src.stop()
})

test('a preview link carries its server and token after the #', () => {
  expect(previewLink('#base=tv.example:8443&tv=t%2F1')).toEqual({ base: 'tv.example:8443', token: 't/1' })
})

test('a link without both a server and a token is no preview', () => {
  for (const hash of ['', '#', '#base=h', '#tv=t', '#base=&tv=t']) expect(previewLink(hash)).toBeNull()
})
