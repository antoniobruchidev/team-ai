import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { services: vi.fn() } }
})

import { ApiError, api } from '../api/client'
import { useServices } from '../store/services'

beforeEach(() => {
  vi.mocked(api.services).mockReset()
  useServices.setState({ data: null, error: null })
})

describe('useServices', () => {
  it('load is deduplicated', async () => {
    let done!: (v: { services: []; errors: [] }) => void
    vi.mocked(api.services).mockReturnValue(new Promise((r) => (done = r)))
    const a = useServices.getState().load()
    const b = useServices.getState().load()
    done({ services: [], errors: [] })
    await Promise.all([a, b])
    expect(api.services).toHaveBeenCalledTimes(1)
    expect(useServices.getState().data).toEqual({ services: [], errors: [] })
    await useServices.getState().load()
    expect(api.services).toHaveBeenCalledTimes(2)
  })

  it('load keeps the failure detail', async () => {
    vi.mocked(api.services).mockRejectedValue(new ApiError(500, 'boom'))
    await useServices.getState().load()
    expect(useServices.getState().error).toBe('boom')
  })

  it('apply sets data, or keeps the detail and returns false', async () => {
    expect(await useServices.getState().apply(Promise.resolve({ services: [], errors: [] }))).toBe(true)
    const ok = await useServices.getState().apply(Promise.reject(new ApiError(409, 'config/services.yaml changed on disk; reload Settings')))
    expect(ok).toBe(false)
    expect(useServices.getState().error).toContain('changed on disk')
  })
})
