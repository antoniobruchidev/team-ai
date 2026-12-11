import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { api, handedFileUrl, setMediaResolver, storageFileUrl, storageThumbUrl } from '../api/client'
import { encodeChunks } from './chunks'
import type { TvMessage } from './protocol'
import { castSource, DIRECT_WAIT_MS, directSource, NAMESPACE, type CastReceiverContext } from './sources'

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
