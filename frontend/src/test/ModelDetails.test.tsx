import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { models: vi.fn(), settingsModels: vi.fn(), putModel: vi.fn() } }
})
vi.mock('../components/settings/SettingsWindow', () => ({
  SettingsWindow: ({ initialTab }: { initialTab?: string }) => <div role="dialog">settings window on {initialTab}</div>,
}))

import { api } from '../api/client'
import { ModelDetails } from '../components/ModelDetails'
import { useModels } from '../store/models'
import type { SettingsModel, SettingsModels } from '../types'

const model = (over: Partial<SettingsModel> & { provider: string; id: string }): SettingsModel => ({
  input_per_m: null,
  output_per_m: null,
  cache_write_per_m: null,
  cache_read_per_m: null,
  per_image: null,
  per_input_image: null,
  per_second: null,
  source: 'shared',
  shadows_shared: false,
  priced: false,
  free: false,
  ...over,
})
const payload = (): SettingsModels => ({
  providers: [
    { name: 'openai', kind: 'openai_compat', base_url: 'https://api.example.com/v1', api_key_env: null, source: 'shared', local: false, key: 'saved' },
  ],
  models: [
    model({ provider: 'openai', id: 'gpt-5.5', input_per_m: 1.25, output_per_m: 10, cache_read_per_m: 0.125, priced: true }),
    model({ provider: 'openai', id: 'raw', source: 'local' }),
    model({ provider: 'openai', id: 'img', per_image: 0.04, per_input_image: 0.01, per_second: { '480p': 0.115, '720p': 0.249 }, priced: true }),
    model({ provider: 'openai', id: 'mixed', input_per_m: 1, per_image: 0.04, per_second: 0.1, priced: true }),
  ],
  errors: { shared: null, local: null },
})

beforeEach(() => {
  vi.clearAllMocks()
  useModels.setState({ data: payload(), catalog: null, error: null })
})
afterEach(cleanup)

describe('ModelDetails', () => {
  it('priced model shows four prices and Edit', () => {
    render(<ModelDetails provider="openai" model="gpt-5.5" locked={false} />)
    expect(screen.getByText(/key saved here/)).toBeInTheDocument()
    expect(screen.getByText('1.25')).toBeInTheDocument()
    expect(screen.getByText('10.00')).toBeInTheDocument()
    expect(screen.getAllByText('—')).toHaveLength(1)
    expect(screen.getByRole('button', { name: 'Edit' })).toBeInTheDocument()
  })

  it('a free model shows Free, no warning and no price inputs', () => {
    const data = payload()
    data.models.push(model({ provider: 'openai', id: 'gratis', input_per_m: 0, output_per_m: 0, free: true, priced: true }))
    useModels.setState({ data })
    render(<ModelDetails provider="openai" model="gratis" locked={false} />)
    expect(screen.getByText('Free')).toBeInTheDocument()
    expect(screen.queryByText('No price for this model. With a cap set, Start is refused until it has one.')).toBeNull()
    expect(screen.queryAllByRole('spinbutton')).toHaveLength(0)
    expect(screen.queryByRole('button', { name: 'Edit' })).toBeNull()
  })

  it('unpriced model shows the warning and price inputs', () => {
    render(<ModelDetails provider="openai" model="raw" locked={false} />)
    expect(screen.getByText('No price for this model. With a cap set, Start is refused until it has one.')).toBeInTheDocument()
    expect(screen.getAllByRole('spinbutton')).toHaveLength(4)
  })

  it('a model missing from the catalog says its cost counts as $0 and can open Settings', async () => {
    render(<ModelDetails provider="openai" model="gone" locked={false} />)
    expect(screen.getByText('Not in Settings → Models: its cost is counted as $0.')).toBeInTheDocument()
    expect(screen.queryAllByRole('spinbutton')).toHaveLength(0)
    await userEvent.click(screen.getByRole('button', { name: 'open in Settings' }))
    expect(screen.getByRole('dialog')).toHaveTextContent('settings window on models')
  })

  it('an unknown provider renders nothing', () => {
    const { container } = render(<ModelDetails provider="nobody" model="gone" locked={false} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('locked hides Edit and disables inputs', () => {
    const { unmount } = render(<ModelDetails provider="openai" model="gpt-5.5" locked />)
    expect(screen.queryByRole('button', { name: 'Edit' })).toBeNull()
    unmount()
    render(<ModelDetails provider="openai" model="raw" locked />)
    for (const i of screen.getAllByRole('spinbutton')) expect(i).toBeDisabled()
  })

  it('Save price puts the model to its source file', async () => {
    vi.mocked(api.putModel).mockResolvedValue(payload())
    vi.mocked(api.models).mockResolvedValue({ providers: [], models: [] })
    render(<ModelDetails provider="openai" model="raw" locked={false} />)
    const [input] = screen.getAllByRole('spinbutton')
    await userEvent.type(input, '3{Enter}')
    await userEvent.click(screen.getByRole('button', { name: 'Save price' }))
    expect(api.putModel).toHaveBeenCalledWith('openai', 'raw', {
      input_per_m: 3,
      output_per_m: null,
      cache_write_per_m: null,
      cache_read_per_m: null,
      per_image: null,
      per_input_image: null,
      per_second: null,
      file: 'local',
    })
  })

  it('model details lists per image and per second', () => {
    render(<ModelDetails provider="openai" model="img" locked={false} />)
    expect(screen.getByText('Per image')).toBeInTheDocument()
    expect(screen.getByText('0.04')).toBeInTheDocument()
    expect(screen.getByText('Per input image')).toBeInTheDocument()
    expect(screen.getByText('0.01')).toBeInTheDocument()
    expect(screen.getByText('Per second')).toBeInTheDocument()
    expect(screen.getByText('480p 0.115, 720p 0.249')).toBeInTheDocument()
    // a media-only model shows no token prices
    expect(screen.queryByText('Input')).toBeNull()
  })

  it('saving token prices from ModelDetails keeps an existing per_image', async () => {
    vi.mocked(api.putModel).mockResolvedValue(payload())
    vi.mocked(api.models).mockResolvedValue({ providers: [], models: [] })
    render(<ModelDetails provider="openai" model="mixed" locked={false} />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit' }))
    const input = screen.getByLabelText('Input')
    await userEvent.clear(input)
    await userEvent.type(input, '2{Enter}')
    await userEvent.click(screen.getByRole('button', { name: 'Save price' }))
    expect(api.putModel).toHaveBeenCalledWith('openai', 'mixed', {
      input_per_m: 2,
      output_per_m: null,
      cache_write_per_m: null,
      cache_read_per_m: null,
      per_image: 0.04,
      per_input_image: null,
      per_second: 0.1,
      file: 'shared',
    })
  })

  it('open in Settings opens the window on Models', async () => {
    render(<ModelDetails provider="openai" model="raw" locked={false} />)
    await userEvent.click(screen.getByRole('button', { name: 'open in Settings' }))
    expect(screen.getByText('settings window on models')).toBeInTheDocument()
    expect(screen.getByRole('dialog').parentElement).toBe(document.body)
  })

  it('a failed first load shows the error and Retry reloads', async () => {
    useModels.setState({ data: null })
    vi.mocked(api.settingsModels).mockRejectedValueOnce(new Error('backend down')).mockResolvedValueOnce(payload())
    render(<ModelDetails provider="openai" model="gpt-5.5" locked={false} />)
    expect(await screen.findByText('backend down')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByRole('button', { name: 'Edit' })).toBeInTheDocument()
    expect(api.settingsModels).toHaveBeenCalledTimes(2)
  })

  it('two concurrent load() calls make one request', async () => {
    useModels.setState({ data: null, error: null })
    vi.mocked(api.settingsModels).mockResolvedValue(payload())
    await Promise.all([useModels.getState().load(), useModels.getState().load()])
    expect(api.settingsModels).toHaveBeenCalledTimes(1)
    vi.mocked(api.settingsModels).mockRejectedValueOnce(new Error('x')).mockResolvedValue(payload())
    await useModels.getState().load()
    await useModels.getState().load()
    expect(api.settingsModels).toHaveBeenCalledTimes(3)
  })
})
