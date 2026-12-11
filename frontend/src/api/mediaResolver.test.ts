import { afterEach, expect, test, vi } from 'vitest'
import {
  api,
  gesturesApi,
  handedFileUrl,
  setMediaResolver,
  setReadOnly,
  setTvData,
  storageFileUrl,
  storageThumbUrl,
  uploadStorage,
} from './client'

afterEach(() => {
  setMediaResolver(null)
  setReadOnly(false)
  setTvData(null)
  vi.unstubAllGlobals()
})

test('without a resolver the URLs are the desktop ones', () => {
  expect(storageThumbUrl('wf', 'n1', 'a b/c.png')).toBe('/api/workflows/wf/storage/n1/thumbs/a%20b/c.png')
  expect(storageFileUrl('wf', 'n1', 'c.png')).toBe('/api/workflows/wf/storage/n1/files/c.png')
  expect(handedFileUrl('wf', 'f1')).toBe('/api/workflows/wf/files/f1')
})

test('a resolver answer is used, and a null falls back to the URL', () => {
  setMediaResolver((kind, _s, a, b) => (kind === 'thumb' ? `data:image/jpeg;base64,${a}${b}` : null))
  expect(storageThumbUrl('wf', 'n1', 'c.png')).toBe('data:image/jpeg;base64,n1c.png')
  expect(storageFileUrl('wf', 'n1', 'c.png')).toBe('/api/workflows/wf/storage/n1/files/c.png')
  expect(handedFileUrl('wf', 'f1')).toBe('/api/workflows/wf/files/f1')
})

test('read-only: no call reaches the owner API, reads and raw fetches included; TV data still answers', async () => {
  const fetch = vi.fn(async () => new Response('null', { status: 200 }))
  vi.stubGlobal('fetch', fetch)
  setReadOnly(true)
  await expect(api.provideInput('r1', 'n1', 'yes')).rejects.toThrow(/read-only/)
  await expect(api.saveWorkflow({ slug: 'a' } as never)).rejects.toThrow(/read-only/)
  await expect(api.operator('wf')).rejects.toThrow(/read-only/)
  await expect(api.nodeLastRun('wf', 'n1')).rejects.toThrow(/read-only/)
  await expect(api.sendVoice('wf', new Blob())).rejects.toThrow(/read-only/)
  await expect(uploadStorage('wf', 'n1', new File(['x'], 'x.txt'))).rejects.toThrow(/read-only/)
  await expect(gesturesApi.poll('wf', 'tab', 'idle')).rejects.toThrow(/read-only/)
  gesturesApi.disconnect('wf', 'tab')
  expect(fetch).not.toHaveBeenCalled()
  setTvData({ nodeLastRun: async () => null, blob: async () => ({ value: 'tv' }) })
  expect(await api.blob('r1', 'b1')).toEqual({ value: 'tv' })
})

test('TV data answers nodeLastRun and blob first; without it the owner API is called', async () => {
  const fetch = vi.fn(async () => new Response('{"value":1}', { status: 200 }))
  vi.stubGlobal('fetch', fetch)
  setTvData({ nodeLastRun: async () => null, blob: async () => ({ value: 'tv' }) })
  expect(await api.blob('r1', 'b1')).toEqual({ value: 'tv' })
  expect(await api.nodeLastRun('wf', 'n1')).toBeNull()
  expect(fetch).not.toHaveBeenCalled()
  setTvData(null)
  await api.blob('r1', 'b1')
  expect(fetch).toHaveBeenCalledWith('/api/runs/r1/blobs/b1', expect.anything())
})
