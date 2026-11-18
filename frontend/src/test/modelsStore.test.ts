import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { models: vi.fn() } }
})

import { ApiError, api } from '../api/client'
import { useModels } from '../store/models'
import type { ModelsResponse, SettingsModels } from '../types'

const payload: SettingsModels = { providers: [], models: [], errors: { shared: null, local: null } }
const catalog = (id: string): ModelsResponse => ({
  providers: [{ name: 'p', kind: 'fake', base_url: null, api_key_env: null }],
  models: [{ id, provider: 'p', input_per_m: 1, output_per_m: 2, cache_write_per_m: null, cache_read_per_m: null, context: null, media: false }],
})

beforeEach(() => {
  vi.mocked(api.models).mockReset()
  useModels.setState({ data: null, catalog: null, error: null })
})

describe('useModels', () => {
  it('apply refreshes the catalog the fields read', async () => {
    vi.mocked(api.models).mockResolvedValue(catalog('new-model'))
    const ok = await useModels.getState().apply(Promise.resolve(payload))
    expect(ok).toBe(true)
    expect(useModels.getState().data).toEqual(payload)
    expect(useModels.getState().catalog?.models[0].id).toBe('new-model')
  })

  it('apply keeps the detail and returns false on failure', async () => {
    const ok = await useModels.getState().apply(Promise.reject(new ApiError(409, 'models.yaml changed on disk')))
    expect(ok).toBe(false)
    expect(useModels.getState().error).toBe('models.yaml changed on disk')
    expect(api.models).not.toHaveBeenCalled()
  })
})
