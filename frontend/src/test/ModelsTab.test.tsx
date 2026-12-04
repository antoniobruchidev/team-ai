import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: {
      models: vi.fn(),
      settingsModels: vi.fn(),
      putProvider: vi.fn(),
      deleteProvider: vi.fn(),
      putModel: vi.fn(),
      deleteModel: vi.fn(),
      moveModels: vi.fn(),
      putProviderKey: vi.fn(),
      deleteProviderKey: vi.fn(),
      reloadModels: vi.fn(),
    },
  }
})

import { ApiError, api } from '../api/client'
import { ModelsTab } from '../components/settings/ModelsTab'
import { isLocalUrl } from '../components/settings/hosts'
import { useModels } from '../store/models'
import type { SettingsModel, SettingsModels, SettingsProvider } from '../types'

const provider = (over: Partial<SettingsProvider> & { name: string }): SettingsProvider => ({
  kind: 'openai_compat',
  base_url: 'https://api.example.com/v1',
  api_key_env: null,
  source: 'shared',
  local: false,
  key: 'none',
  ...over,
})
const model = (over: Partial<SettingsModel> & { provider: string; id: string }): SettingsModel => ({
  input_per_m: 1,
  output_per_m: 2,
  cache_write_per_m: null,
  cache_read_per_m: null,
  per_image: null,
  per_input_image: null,
  per_second: null,
  source: 'shared',
  shadows_shared: false,
  priced: true,
  free: false,
  ...over,
})
const payload = (over: Partial<SettingsModels> = {}): SettingsModels => ({
  providers: [
    provider({ name: 'deepinfra', base_url: 'https://api.deepinfra.com/v1/openai', api_key_env: 'DEEPINFRA_API_KEY', key: 'env' }),
    provider({ name: 'anthropic', kind: 'anthropic', base_url: 'https://api.anthropic.com/v1', key: 'saved' }),
    provider({ name: 'openrouter', base_url: 'https://openrouter.ai/api/v1', key: 'none' }),
    provider({ name: 'local', base_url: 'http://localhost:8001/v1', source: 'local', local: true, key: 'not_needed' }),
  ],
  models: [
    model({ provider: 'deepinfra', id: 'nvidia/Nemotron', input_per_m: null, output_per_m: null, priced: false }),
    model({ provider: 'deepinfra', id: 'meta-llama/Llama-5', input_per_m: 0.3, output_per_m: 0.6, cache_read_per_m: 0.15 }),
    model({ provider: 'anthropic', id: 'claude-sonnet', input_per_m: 2, output_per_m: 10, cache_write_per_m: 2.5, cache_read_per_m: 0.2 }),
    model({ provider: 'local', id: 'qwen', source: 'local', input_per_m: 0, output_per_m: 0 }),
  ],
  errors: { shared: null, local: null },
  ...over,
})

beforeEach(() => {
  for (const fn of Object.values(api)) (fn as ReturnType<typeof vi.fn>).mockReset()
  vi.mocked(api.models).mockResolvedValue({ providers: [], models: [] })
  vi.mocked(api.settingsModels).mockResolvedValue(payload())
  useModels.setState({ data: payload(), catalog: null, error: null })
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('isLocalUrl', () => {
  it.each([
    'http://localhost:8001/v1',
    'http://127.0.0.1/v1',
    'http://[::1]/v1',
    'http://10.1.2.3/v1',
    'http://172.20.0.5/v1',
    'http://192.168.1.9:8000/v1',
    'http://[fd00::1]/v1',
    'http://box.lan/v1',
    'http://gpu.local/v1',
    'http://x.internal/v1',
    'http://Box.LAN./v1',
    ' http://box.lan/v1',
  ])('%s is local', (url) => expect(isLocalUrl(url)).toBe(true))
  it.each(['https://api.deepinfra.com/v1/openai', 'http://172.32.0.1/v1', 'http://[127.0.0.1]/', 'http://[box.lan]/', 'not a url', '', null, undefined])(
    '%s is not local',
    (url) => expect(isLocalUrl(url as string)).toBe(false),
  )
})

describe('ModelsTab', () => {
  it('groups models by provider with key chips', () => {
    render(<ModelsTab />)
    const group = (name: string) => screen.getByTestId(`provider-${name}`)
    expect(within(group('deepinfra')).getByText('key from .env')).toBeTruthy()
    expect(within(group('deepinfra')).getByText('1 without price')).toBeTruthy()
    expect(within(group('deepinfra')).getByText('meta-llama/Llama-5')).toBeTruthy()
    expect(within(group('anthropic')).getByText('key saved here')).toBeTruthy()
    expect(within(group('anthropic')).getByText('claude-sonnet')).toBeTruthy()
    expect(within(group('openrouter')).getByText('no key')).toBeTruthy()
    expect(within(group('local')).getByText('no key needed')).toBeTruthy()
    expect(within(group('local')).getByText('this machine only', { selector: '.settings-badge' })).toBeTruthy()
    expect(within(group('anthropic')).queryByText('1 without price')).toBeNull()
    expect(screen.getByText('USD per 1M tokens. A running Operator keeps its prices until its next Start.')).toBeTruthy()
  })

  it('shows the no-price warning and Add price opens inputs', async () => {
    render(<ModelsTab />)
    expect(screen.getByText('no price — a capped Start is refused')).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: 'Add price' }))
    for (const col of ['Input', 'Cache write', 'Cache read', 'Output']) {
      expect(screen.getByLabelText(`nvidia/Nemotron ${col}`)).toBeTruthy()
    }
    expect(screen.queryByText('no price — a capped Start is refused')).toBeNull()
  })

  it('saving prices sends the four prices with null for empty', async () => {
    vi.mocked(api.putModel).mockResolvedValue(payload())
    render(<ModelsTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Add price' }))
    await userEvent.type(screen.getByLabelText('nvidia/Nemotron Input'), '1.5')
    await userEvent.type(screen.getByLabelText('nvidia/Nemotron Output'), '6')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(api.putModel).toHaveBeenCalledWith('deepinfra', 'nvidia/Nemotron', {
      input_per_m: 1.5,
      output_per_m: 6,
      cache_write_per_m: null,
      cache_read_per_m: null,
      per_image: null,
      per_input_image: null,
      per_second: null,
      file: 'shared',
    })
  })

  it('model media prices edit and save', async () => {
    const video = model({
      provider: 'deepinfra', id: 'wan-video', input_per_m: null, output_per_m: null,
      per_second: { '480p': 0.115 }, per_input_image: 0.01,
    })
    const media = payload({ models: [video, model({ provider: 'deepinfra', id: 'plain' })] })
    vi.mocked(api.settingsModels).mockResolvedValue(media)
    vi.mocked(api.putModel).mockResolvedValue(media)
    useModels.setState({ data: media })
    render(<ModelsTab />)
    // the second row shows only for a model with a media price
    const mediaRow = screen.getByTestId('media-wan-video')
    expect(mediaRow).toHaveTextContent('Per input image 0.01')
    expect(mediaRow).toHaveTextContent('Per second 480p 0.115')
    expect(screen.queryByTestId('media-plain')).toBeNull()

    await userEvent.click(screen.getByRole('button', { name: 'Edit wan-video' }))
    await userEvent.type(screen.getByLabelText('wan-video Per image'), '0.04{Enter}')
    expect(screen.getByLabelText('wan-video resolution 1')).toHaveValue('480p')
    expect(screen.getByLabelText('wan-video per second 1')).toHaveValue(0.115)
    await userEvent.click(screen.getByRole('button', { name: 'Add a resolution to wan-video' }))
    await userEvent.type(screen.getByLabelText('wan-video resolution 2'), '720p')
    await userEvent.type(screen.getByLabelText('wan-video per second 2'), '0.249{Enter}')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(api.putModel).toHaveBeenCalledWith('deepinfra', 'wan-video', {
      input_per_m: null,
      output_per_m: null,
      cache_write_per_m: null,
      cache_read_per_m: null,
      per_image: 0.04,
      per_input_image: 0.01,
      per_second: { '480p': 0.115, '720p': 0.249 },
      file: 'shared',
    })
  })

  it('a flat per-second price saves as a number, and a resolution without a price blocks Save', async () => {
    vi.mocked(api.putModel).mockResolvedValue(payload())
    render(<ModelsTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit meta-llama/Llama-5' }))
    await userEvent.click(screen.getByRole('button', { name: 'Add a resolution to meta-llama/Llama-5' }))
    await userEvent.type(screen.getByLabelText('meta-llama/Llama-5 resolution 1'), '480p')
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled()
    await userEvent.click(screen.getByRole('button', { name: 'Remove resolution 1 of meta-llama/Llama-5' }))
    await userEvent.type(screen.getByLabelText('meta-llama/Llama-5 Per second'), '0.2{Enter}')
    // a bad media price blocks Save until it is fixed
    const perImage = screen.getByLabelText('meta-llama/Llama-5 Per image')
    await userEvent.type(perImage, '-1{Enter}')
    expect(screen.getByText('Enter a number of dollars, 0 or more; leave it empty for none.')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled()
    await userEvent.clear(perImage)
    await userEvent.keyboard('{Enter}')
    expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled()
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(api.putModel).toHaveBeenCalledWith('deepinfra', 'meta-llama/Llama-5', expect.objectContaining({ input_per_m: 0.3, per_second: 0.2, per_image: null }))
  })

  it('a mistyped price is refused', async () => {
    vi.mocked(api.putModel).mockResolvedValue(payload())
    render(<ModelsTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Add price' }))
    const input = screen.getByLabelText('nvidia/Nemotron Input')
    // A number input reports '' for text it cannot parse, with validity.badInput set.
    Object.defineProperty(input, 'validity', { value: { badInput: true }, configurable: true })
    await userEvent.click(input)
    await userEvent.keyboard('{Enter}')
    expect(input).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByText('Enter a number of dollars per 1M tokens, 0 or more; leave it empty for none.')).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(api.putModel).not.toHaveBeenCalled()
    // a negative number is refused the same way
    Object.defineProperty(input, 'validity', { value: { badInput: false }, configurable: true })
    await userEvent.type(input, '-3')
    await userEvent.keyboard('{Enter}')
    expect(input).toHaveAttribute('aria-invalid', 'true')
    expect(api.putModel).not.toHaveBeenCalled()
  })

  it('new provider at a .lan address defaults to this machine only', async () => {
    render(<ModelsTab />)
    await userEvent.click(screen.getByRole('button', { name: '+ Provider' }))
    const sw = screen.getByLabelText('Provider file: this machine only') as HTMLInputElement
    expect(sw.checked).toBe(false)
    await userEvent.type(screen.getByLabelText('Address'), 'http://box.lan/v1')
    expect(sw.checked).toBe(true)
    expect(screen.queryByText('This file is committed to a public repo.')).toBeNull()
    // once the owner touches the switch, the address stops deciding
    await userEvent.click(sw)
    expect(sw.checked).toBe(false)
    await userEvent.clear(screen.getByLabelText('Address'))
    await userEvent.type(screen.getByLabelText('Address'), 'http://gpu.lan/v1')
    expect(sw.checked).toBe(false)
  })

  it('shows the public-repo note for a private address in the shared file', async () => {
    const home = payload({ providers: [provider({ name: 'home', base_url: 'http://192.168.1.9:8000/v1', key: 'none' })], models: [] })
    vi.mocked(api.settingsModels).mockResolvedValue(home)
    useModels.setState({ data: home })
    render(<ModelsTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit provider home' }))
    expect(screen.getByText('This file is committed to a public repo.')).toBeTruthy()
    await userEvent.click(screen.getByLabelText('Provider file: this machine only'))
    expect(screen.queryByText('This file is committed to a public repo.')).toBeNull()
  })

  it('the key field is cleared after save and never prefilled', async () => {
    vi.mocked(api.putProvider).mockResolvedValue(payload())
    vi.mocked(api.putProviderKey).mockResolvedValue(payload())
    render(<ModelsTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit provider deepinfra' }))
    const key = screen.getByLabelText('API key') as HTMLInputElement
    expect(key.value).toBe('')
    expect(key.type).toBe('password')
    expect(key.placeholder).toBe('key set (from .env)')
    await userEvent.type(key, 'sk-secret-123')
    await userEvent.click(screen.getByRole('button', { name: 'Save provider' }))
    await waitFor(() => expect(api.putProviderKey).toHaveBeenCalledWith('deepinfra', 'sk-secret-123'))
    expect(api.putProvider).toHaveBeenCalledWith('deepinfra', { kind: 'openai_compat', base_url: 'https://api.deepinfra.com/v1/openai', file: 'shared', create: false })
    expect((screen.getByLabelText('API key') as HTMLInputElement).value).toBe('')
    expect(document.body.innerHTML).not.toContain('sk-secret-123')
  })

  it('the key field is cleared even when the save fails', async () => {
    vi.mocked(api.putProvider).mockRejectedValue(new ApiError(422, 'bad address'))
    render(<ModelsTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit provider deepinfra' }))
    await userEvent.type(screen.getByLabelText('API key'), 'sk-secret-123')
    await userEvent.click(screen.getByRole('button', { name: 'Save provider' }))
    await waitFor(() => expect(screen.getByText('bad address')).toBeTruthy())
    expect(api.putProviderKey).not.toHaveBeenCalled()
    expect((screen.getByLabelText('API key') as HTMLInputElement).value).toBe('')
    expect(document.body.innerHTML).not.toContain('sk-secret-123')
  })

  it('Remove key shows only for a saved key', async () => {
    vi.mocked(api.deleteProviderKey).mockResolvedValue(payload())
    render(<ModelsTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit provider deepinfra' }))
    expect(screen.queryByRole('button', { name: 'Remove key' })).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Edit provider anthropic' }))
    await userEvent.click(screen.getByRole('button', { name: 'Remove key' }))
    expect(api.deleteProviderKey).toHaveBeenCalledWith('anthropic')
  })

  it('delete provider confirms with the count of its own file', async () => {
    const confirm = vi.fn().mockReturnValue(true)
    vi.stubGlobal('confirm', confirm)
    vi.mocked(api.deleteProvider).mockResolvedValue({ ...payload(), removed_models: 0 })
    render(<ModelsTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit provider deepinfra' }))
    await userEvent.click(screen.getByRole('button', { name: 'Delete provider' }))
    expect(confirm).toHaveBeenCalledWith('Delete deepinfra and its 2 models?')
    expect(api.deleteProvider).toHaveBeenCalledWith('deepinfra')
  })

  it('the delete confirm counts only models in the provider file', async () => {
    const confirm = vi.fn().mockReturnValue(true)
    vi.stubGlobal('confirm', confirm)
    const d = payload({
      providers: [provider({ name: 'p' })],
      models: [model({ provider: 'p', id: 'a' }), model({ provider: 'p', id: 'b', source: 'local' })],
    })
    vi.mocked(api.settingsModels).mockResolvedValue(d)
    useModels.setState({ data: d })
    vi.mocked(api.deleteProvider).mockResolvedValue({ ...d, removed_models: 0 })
    render(<ModelsTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit provider p' }))
    await userEvent.click(screen.getByRole('button', { name: 'Delete provider' }))
    expect(confirm).toHaveBeenCalledWith('Delete p and its 1 model?')
  })

  it('deleting a provider with no models asks nothing', async () => {
    const confirm = vi.fn()
    vi.stubGlobal('confirm', confirm)
    const d = payload({ providers: [provider({ name: 'p' })], models: [] })
    vi.mocked(api.settingsModels).mockResolvedValue(d)
    useModels.setState({ data: d })
    vi.mocked(api.deleteProvider).mockResolvedValue({ ...d, removed_models: 0 })
    render(<ModelsTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit provider p' }))
    await userEvent.click(screen.getByRole('button', { name: 'Delete provider' }))
    expect(confirm).not.toHaveBeenCalled()
    expect(api.deleteProvider).toHaveBeenCalledWith('p')
  })

  it('the stay-in-local-file hint shows only when an existing provider is switched to shared', async () => {
    const HINT = "Its models stay in this machine's file; move each one with its own switch."
    render(<ModelsTab />)
    // a local provider switched off: hint
    await userEvent.click(screen.getByRole('button', { name: 'Edit provider local' }))
    expect(screen.queryByText(HINT)).toBeNull()
    const sw = screen.getByLabelText('Provider file: this machine only')
    await userEvent.click(sw)
    expect(screen.getByText(HINT)).toBeTruthy()
    await userEvent.click(sw)
    expect(screen.queryByText(HINT)).toBeNull()
  })

  it('no hint for a shared provider switched to local, nor for a new provider', async () => {
    const HINT = "Its models stay in this machine's file; move each one with its own switch."
    render(<ModelsTab />)
    await userEvent.click(screen.getByRole('button', { name: '+ Provider' }))
    const sw = screen.getByLabelText('Provider file: this machine only')
    await userEvent.click(sw)
    await userEvent.click(sw)
    expect(screen.queryByText(HINT)).toBeNull()
  })

  it('declining the confirm deletes nothing', async () => {
    vi.stubGlobal('confirm', vi.fn().mockReturnValue(false))
    render(<ModelsTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit provider deepinfra' }))
    await userEvent.click(screen.getByRole('button', { name: 'Delete provider' }))
    expect(api.deleteProvider).not.toHaveBeenCalled()
  })

  it('a drift error shows Reload', async () => {
    vi.mocked(api.putModel).mockRejectedValue(new ApiError(409, 'config/models.yaml changed on disk; reload Settings'))
    vi.mocked(api.reloadModels).mockResolvedValue(payload())
    render(<ModelsTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Add price' }))
    await userEvent.type(screen.getByLabelText('nvidia/Nemotron Input'), '1')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('config/models.yaml changed on disk; reload Settings')).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: 'Reload' }))
    expect(api.reloadModels).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(screen.queryByText('config/models.yaml changed on disk; reload Settings')).toBeNull())
  })

  it('a non-drift error shows without Reload', async () => {
    vi.mocked(api.deleteModel).mockRejectedValue(new ApiError(422, 'no such model'))
    render(<ModelsTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Delete meta-llama/Llama-5' }))
    expect(await screen.findByText('no such model')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Reload' })).toBeNull()
  })

  it('a file error shows its path with Reload', async () => {
    const bad = payload({ errors: { shared: 'bad yaml', local: 'worse yaml' } })
    vi.mocked(api.settingsModels).mockResolvedValue(bad)
    useModels.setState({ data: bad })
    render(<ModelsTab />)
    expect(screen.getByText('config/models.yaml: bad yaml')).toBeTruthy()
    expect(screen.getByText('config/local-models.yaml: worse yaml')).toBeTruthy()
    expect(screen.getAllByRole('button', { name: 'Reload' })).toHaveLength(2)
  })

  it('the this-machine-only switch on a model calls move', async () => {
    vi.mocked(api.moveModels).mockResolvedValue(payload())
    render(<ModelsTab />)
    await userEvent.click(screen.getByLabelText('meta-llama/Llama-5: this machine only'))
    expect(api.moveModels).toHaveBeenCalledWith({ provider: 'deepinfra', id: 'meta-llama/Llama-5', to: 'local' })
    await userEvent.click(screen.getByLabelText('qwen: this machine only'))
    expect(api.moveModels).toHaveBeenLastCalledWith({ provider: 'local', id: 'qwen', to: 'shared' })
  })

  it('ticking Free shows 0 in disabled price inputs and saves free: true', async () => {
    vi.mocked(api.putModel).mockResolvedValue(payload())
    render(<ModelsTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit meta-llama/Llama-5' }))
    const fields = ['Input', 'Cache write', 'Cache read', 'Output', 'Per image', 'Per input image', 'Per second'].map(
      (col) => `meta-llama/Llama-5 ${col}`,
    )
    expect(screen.getByLabelText('meta-llama/Llama-5 Input')).toHaveValue(0.3)
    await userEvent.click(screen.getByRole('checkbox', { name: 'meta-llama/Llama-5 Free' }))
    for (const f of fields) {
      expect(screen.getByLabelText(f)).toHaveValue(0)
      expect(screen.getByLabelText(f)).toBeDisabled()
    }
    expect(screen.queryByRole('button', { name: 'Add a resolution to meta-llama/Llama-5' })).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(api.putModel).toHaveBeenCalledWith('deepinfra', 'meta-llama/Llama-5', expect.objectContaining({ free: true, file: 'shared' }))
  })

  it('unticking Free makes the price inputs editable and empty', async () => {
    render(<ModelsTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit meta-llama/Llama-5' }))
    const box = screen.getByRole('checkbox', { name: 'meta-llama/Llama-5 Free' })
    await userEvent.click(box)
    await userEvent.click(box)
    for (const col of ['Input', 'Output', 'Per image', 'Per second']) {
      const input = screen.getByLabelText(`meta-llama/Llama-5 ${col}`)
      expect(input).toBeEnabled()
      expect(input).toHaveValue(null)
    }
  })

  it('a free row shows free and no price warning, and its editor starts ticked', async () => {
    const free = payload({
      models: [model({ provider: 'deepinfra', id: 'gratis', input_per_m: 0, output_per_m: 0, free: true, priced: true })],
    })
    useModels.setState({ data: free })
    vi.mocked(api.settingsModels).mockResolvedValue(free)
    render(<ModelsTab />)
    const row = screen.getByText('gratis').closest('tr')!
    expect(within(row).getByText('free')).toBeTruthy()
    expect(screen.queryByText('no price — a capped Start is refused')).toBeNull()
    expect(screen.queryByText(/without price/)).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Edit gratis' }))
    expect(screen.getByRole('checkbox', { name: 'gratis Free' })).toBeChecked()
    expect(screen.getByLabelText('gratis Input')).toBeDisabled()
    vi.mocked(api.putModel).mockResolvedValue(free)
    await userEvent.click(screen.getByRole('checkbox', { name: 'gratis Free' }))
    await userEvent.type(screen.getByLabelText('gratis Input'), '1{Enter}')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(api.putModel).toHaveBeenCalledWith('deepinfra', 'gratis', expect.objectContaining({ free: false, input_per_m: 1 }))
  })

  it('no Free checkbox for a local provider model', async () => {
    render(<ModelsTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit qwen' }))
    expect(screen.getByLabelText('qwen Input')).toBeTruthy()
    expect(screen.queryByRole('checkbox', { name: 'qwen Free' })).toBeNull()
  })

  it('marks a local model that shadows a shared one', () => {
    const shadow = payload({ models: [model({ provider: 'local', id: 'qwen', source: 'local', shadows_shared: true })] })
    vi.mocked(api.settingsModels).mockResolvedValue(shadow)
    useModels.setState({ data: shadow })
    render(<ModelsTab />)
    expect(screen.getByText('replaces the shared entry')).toBeTruthy()
  })

  it('+ Model adds a row with an id input and saves under the provider file', async () => {
    vi.mocked(api.putModel).mockResolvedValue(payload())
    render(<ModelsTab />)
    const group = within(screen.getByTestId('provider-anthropic'))
    await userEvent.click(group.getByRole('button', { name: '+ Model' }))
    await userEvent.type(group.getByLabelText('New model id'), 'claude-new')
    await userEvent.type(group.getByLabelText('claude-new Input'), '3')
    await userEvent.click(group.getByRole('button', { name: 'Save' }))
    expect(api.putModel).toHaveBeenCalledWith('anthropic', 'claude-new', {
      input_per_m: 3,
      output_per_m: null,
      cache_write_per_m: null,
      cache_read_per_m: null,
      per_image: null,
      per_input_image: null,
      per_second: null,
      file: 'shared',
      create: true,
    })
  })

  it('+ Provider saves with create: true', async () => {
    vi.mocked(api.putProvider).mockResolvedValue(payload())
    render(<ModelsTab />)
    await userEvent.click(screen.getByRole('button', { name: '+ Provider' }))
    await userEvent.type(screen.getByPlaceholderText('e.g. fireworks'), 'fireworks')
    await userEvent.type(screen.getByLabelText('Address'), 'https://api.fireworks.example/v1')
    await userEvent.click(screen.getByRole('button', { name: 'Save provider' }))
    await waitFor(() => expect(api.putProvider).toHaveBeenCalledWith('fireworks', {
      kind: 'openai_compat', base_url: 'https://api.fireworks.example/v1', file: 'shared', create: true,
    }))
  })

  it('filter matches provider name and model id', async () => {
    render(<ModelsTab />)
    const filter = screen.getByPlaceholderText('Filter models…')
    await userEvent.type(filter, 'LLAMA')
    expect(screen.getByText('meta-llama/Llama-5')).toBeTruthy()
    expect(screen.queryByText('claude-sonnet')).toBeNull()
    expect(screen.queryByTestId('provider-anthropic')).toBeNull()
    await userEvent.clear(filter)
    await userEvent.type(filter, 'anthrop')
    expect(screen.getByText('claude-sonnet')).toBeTruthy()
    expect(screen.queryByText('meta-llama/Llama-5')).toBeNull()
  })

  it('fake provider is not shown', () => {
    render(<ModelsTab />)
    expect(screen.queryByTestId('provider-fake')).toBeNull()
    expect(screen.getAllByTestId(/^provider-/)).toHaveLength(4)
  })

  it('loads the payload on mount', async () => {
    useModels.setState({ data: null })
    render(<ModelsTab />)
    expect(await screen.findByTestId('provider-deepinfra')).toBeTruthy()
    expect(api.settingsModels).toHaveBeenCalled()
  })
})
