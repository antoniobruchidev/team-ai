import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { api, gesturesApi, handedFileUrl, setMediaResolver, shellApi, storageFileUrl, storageThumbUrl } from '../api/client'
import { signedFetch, signedSocket, signedUrl } from '../api/signIn'
import { useShell } from '../store/shell'

const STORED = 'teamai.sign-in'
const fetched = vi.fn<(path: string, init?: RequestInit) => Promise<Response>>()
const sockets = vi.fn()

beforeEach(() => {
  localStorage.setItem(STORED, JSON.stringify({ key: 'page-key', media: 'media/key' }))
  fetched.mockReset()
  fetched.mockImplementation(async () => new Response('{}', { status: 200 }))
  sockets.mockReset()
  vi.stubGlobal('fetch', fetched)
  vi.stubGlobal('WebSocket', class { constructor(...args: unknown[]) { sockets(...args) } })
})
afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
  useShell.setState({ unlock: null })
})

const sent = (n = 0) => (fetched.mock.calls[n][1]?.headers ?? {}) as Record<string, string>

test('every call sends the page key and keeps its own headers', async () => {
  await api.importWorkflow({ a: 1 })
  expect(sent()).toEqual({ 'Content-Type': 'application/json', 'X-TeamAI-Key': 'page-key' })
})

test('the key goes to no other address', async () => {
  await signedFetch('https://evil.example/x')
  await signedFetch('//evil.example/x')
  expect(sent(0)).toEqual({})
  expect(sent(1)).toEqual({})
})

test('a socket gives the key as a subprotocol, never in its address', () => {
  signedSocket('ws://x/ws/runs/1')
  expect(sockets).toHaveBeenCalledWith('ws://x/ws/runs/1', ['teamai', 'teamai-key.page-key'])
})

test('pictures, downloads and files carry the media key, never the page key', () => {
  for (const url of [storageFileUrl('wf', 'n', 'a b/c.png'), storageThumbUrl('wf', 'n', 'c.png'), handedFileUrl('wf', 'f1'),
    api.packageArchiveUrl('wf', 2)]) {
    expect(url).toMatch(/\?media=media%2Fkey$/)
    expect(url).not.toContain('page-key')
  }
})

test('the TV keeps its own addresses', () => {
  setMediaResolver(() => 'https://tv/x')
  expect(storageFileUrl('wf', 'n', 'c.png')).toBe('https://tv/x')
  setMediaResolver(null)
})

test.each(['', 'not json', '{"key": 1}', 'null'])('a browser that is not signed in sends nothing of its own: %s', async (stored) => {
  localStorage.setItem(STORED, stored)
  await signedFetch('/api/x')
  signedSocket('ws://x')
  expect(sent()).toEqual({})
  expect(sockets).toHaveBeenCalledWith('ws://x')
  expect(signedUrl('/f')).toBe('/f')
})

test('what a closing page sends is signed in and outlives it', () => {
  gesturesApi.disconnect('wf', 'tab')
  shellApi.lockLeaving('the-unlock')
  for (const [, init] of fetched.mock.calls) expect(init).toMatchObject({ method: 'POST', keepalive: true })
  expect(sent(0)).toEqual({ 'X-TeamAI-Key': 'page-key' })
  expect(sent(1)).toEqual({ 'X-TeamAI-Key': 'page-key', 'X-Shell-Unlock': 'the-unlock' })
})

test.each([
  ['a save', () => api.importWorkflow({})],
  ['an approval', () => api.approveProposal(1)],
])('%s shows the shell unlock only once it was refused', async (_, send) => {
  useShell.setState({ unlock: 'the-unlock' })
  await send()
  expect(fetched).toHaveBeenCalledTimes(1)
  expect(sent()).not.toHaveProperty('X-Shell-Unlock')
  fetched.mockReset()
  fetched.mockResolvedValueOnce(new Response('{"detail": "needs the shell password"}', { status: 403 }))
  fetched.mockResolvedValueOnce(new Response('{}', { status: 200 }))
  await send()
  expect(sent(1)).toMatchObject({ 'X-Shell-Unlock': 'the-unlock' })
})

test('a refused save with the shell locked is not sent again', async () => {
  fetched.mockResolvedValue(new Response('{"detail": "needs the shell password"}', { status: 403 }))
  await expect(api.importWorkflow({})).rejects.toThrow('needs the shell password')
  expect(fetched).toHaveBeenCalledTimes(1)
})
