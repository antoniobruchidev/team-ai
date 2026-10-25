import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, api } from '../api/client'
import type { Workflow } from '../types'

function mockFetch(status: number, body: unknown) {
  const fn = vi.fn().mockResolvedValue(
    new Response(JSON.stringify(body), {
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
      settings: { concurrency: 4, max_iterations_per_node: 20 },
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
})
