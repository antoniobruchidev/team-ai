import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  ApiError, api, deleteLeftoverStorage, deleteStorageFile, getSandbox, listLeftoverStorage, listStorage,
  storageFileUrl, uploadStorage,
} from '../api/client'
import type { Workflow } from '../types'

function mockFetch(status: number, body: unknown) {
  const fn = vi.fn().mockImplementation(async () =>
    new Response(status === 204 ? null : JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    }),
  )
  globalThis.fetch = fn as unknown as typeof fetch
  return fn
}

afterEach(() => vi.restoreAllMocks())

describe('api client', () => {
  it('saveWorkflow throws ApiError with detail on 400', async () => {
    mockFetch(400, { detail: { issues: [{ level: 'error', message: 'x' }] } })
    const wf: Workflow = {
      version: 1, name: 'W', slug: 'w', nodes: [], edges: [],
      settings: { concurrency: 4, max_iterations_per_node: 20 }, revision: 0,
    }
    const err = await api.saveWorkflow(wf).then(
      () => null,
      (e: unknown) => e,
    )
    expect(err).toBeInstanceOf(ApiError)
    const apiErr = err as ApiError
    expect(apiErr.status).toBe(400)
    expect((apiErr.detail as { issues: { message: string }[] }).issues[0].message).toBe('x')
  })

  it('nodes() returns parsed list', async () => {
    const list = [{ name: 'goal', family: 'io', title: 'Goal' }]
    const fetchMock = mockFetch(200, list)
    const result = await api.nodes()
    expect(result).toEqual(list)
    expect(fetchMock.mock.calls[0][0]).toBe('/api/nodes')
  })

  it('a 401 response produces ApiError with status 401', async () => {
    mockFetch(401, { detail: 'not signed in' })
    const err = await api.nodes().then(
      () => null,
      (e: unknown) => e,
    )
    expect(err).toBeInstanceOf(ApiError)
    expect((err as ApiError).status).toBe(401)
  })

  it('emit posts {port, value} to the run emit route', async () => {
    const fetchMock = mockFetch(202, {})
    await api.emit('r1', 'out', { a: 1 })
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('/api/runs/r1/emit')
    expect(init.method).toBe('POST')
    expect(JSON.parse(init.body)).toEqual({ port: 'out', value: { a: 1 } })
  })

  it('setOperatorMode puts {mode}', async () => {
    const fetchMock = mockFetch(200, {})
    await api.setOperatorMode('w', 'monitor')
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('/api/workflows/w/operator/mode')
    expect(init.method).toBe('PUT')
    expect(JSON.parse(init.body)).toEqual({ mode: 'monitor' })
  })

  it('keeps a JSON error body without a detail key as the detail', async () => {
    mockFetch(409, { used_by: ['wf-a', 'wf-b'] })
    const err = await api.deleteLibraryVersion('shout', 1).then(
      () => null,
      (e: unknown) => e,
    )
    expect(err).toBeInstanceOf(ApiError)
    expect((err as ApiError).status).toBe(409)
    expect((err as ApiError).detail).toEqual({ used_by: ['wf-a', 'wf-b'] })
  })

  it('sendVoice posts FormData with an audio field named by the blob type', async () => {
    const fn = mockFetch(200, { text: 'hi' })
    for (const [type, name] of [
      ['audio/webm;codecs=opus', 'clip.webm'],
      ['audio/mp4', 'clip.mp4'],
      ['', 'clip.webm'],
    ]) {
      await api.sendVoice('my wf', new Blob(['a'], { type }))
      const [url, init] = fn.mock.calls.at(-1)!
      expect(url).toBe('/api/workflows/my%20wf/operator/voice')
      const file = (init.body as FormData).get('audio') as File
      expect(file.name).toBe(name)
      fn.mockResolvedValue(new Response(JSON.stringify({ text: 'hi' })))
    }
  })

  it('sendVoice throws the backend detail', async () => {
    mockFetch(409, { detail: 'a clip is already being transcribed' })
    const err = await api.sendVoice('w', new Blob(['a'])).catch((e: unknown) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect((err as ApiError).message).toBe('a clip is already being transcribed')
  })

  it('sendKey posts the key', async () => {
    const fn = vi.fn().mockResolvedValue(new Response(null, { status: 204 }))
    globalThis.fetch = fn as unknown as typeof fetch
    await api.sendKey('w', 'esc')
    expect(fn.mock.calls[0][1].body).toBe(JSON.stringify({ key: 'esc' }))
  })
})

describe('storage client', () => {
  it('builds file urls with each path segment encoded', () => {
    expect(storageFileUrl('wf', 'st 1', 'sub dir/a#b.png')).toBe('/api/workflows/wf/storage/st%201/files/sub%20dir/a%23b.png')
  })

  it('lists, uploads, deletes and handles leftovers', async () => {
    const fetchMock = mockFetch(200, { files: [], total: 0, cut: false })
    await listStorage('wf', 'st')
    expect(fetchMock.mock.calls[0][0]).toBe('/api/workflows/wf/storage/st/files')
    await uploadStorage('wf', 'st', new File(['x'], 'a.txt'))
    const [url, init] = fetchMock.mock.calls[1]
    expect(url).toBe('/api/workflows/wf/storage/st/files')
    expect(init.method).toBe('POST')
    expect((init.body as FormData).get('file')).toBeInstanceOf(File)
    const del = mockFetch(204, undefined)
    await deleteStorageFile('wf', 'st', 'd/a.txt')
    expect(del.mock.calls[0][0]).toBe('/api/workflows/wf/storage/st/files/d/a.txt')
    expect(del.mock.calls[0][1].method).toBe('DELETE')
    const sb = mockFetch(200, { available: true, network: false, reason: null })
    expect((await getSandbox()).available).toBe(true)
    expect(sb.mock.calls[0][0]).toBe('/api/sandbox')
    const lo = mockFetch(200, [])
    await listLeftoverStorage()
    expect(lo.mock.calls[0][0]).toBe('/api/storage/leftover')
    const dl = mockFetch(204, undefined)
    await deleteLeftoverStorage('wf', 'st')
    expect(dl.mock.calls[0][0]).toBe('/api/storage/leftover/wf/st')
  })

  it('an upload failure throws ApiError', async () => {
    mockFetch(413, { detail: 'storage full (limit 10 GB)' })
    await expect(uploadStorage('wf', 'st', new File(['x'], 'a.txt'))).rejects.toMatchObject({ status: 413 })
  })
})
