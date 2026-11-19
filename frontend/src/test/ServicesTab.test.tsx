import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: {
      services: vi.fn(),
      reloadServices: vi.fn(),
      putService: vi.fn(),
      deleteService: vi.fn(),
      moveService: vi.fn(),
      putServiceKey: vi.fn(),
      deleteServiceKey: vi.fn(),
      putServiceProvider: vi.fn(),
      deleteServiceProvider: vi.fn(),
      moveServiceProvider: vi.fn(),
      putServiceProviderKey: vi.fn(),
      deleteServiceProviderKey: vi.fn(),
    },
  }
})

import { ApiError, api } from '../api/client'
import { ServicesTab } from '../components/settings/ServicesTab'
import { useServices } from '../store/services'
import type { ProviderEntry, ServiceEntry, ServicesResponse } from '../types'

const svc = (over: Partial<ServiceEntry> & { id: string }): ServiceEntry => ({
  title: over.id,
  charge: 'hour',
  unit: null,
  per: 1,
  price: null,
  key: null,
  source: 'shared',
  key_state: 'not_needed',
  ...over,
})
const payload = (): ServicesResponse => ({
  services: [
    svc({ id: 'gpu', title: 'GPU pod', price: 0.4 }),
    svc({ id: 'tts', title: 'Speech', charge: 'unit', unit: 'characters', per: 1000, price: 0.3, key: 'TTS_KEY', key_state: 'set', source: 'local' }),
    svc({ id: 'maps', title: 'Maps', charge: 'unit', unit: 'request', key: 'MAPS_KEY', key_state: 'none' }),
  ],
  providers: [],
  errors: [],
})
const prov = (over: Partial<ProviderEntry> & { id: string }): ProviderEntry => ({
  title: over.id,
  kind: 'plain',
  key: null,
  source: 'local',
  key_state: 'not_needed',
  ...over,
})
const withProviders = (): ServicesResponse => ({
  providers: [
    prov({ id: 'speechco', title: 'SpeechCo', key: 'SPEECH_KEY', key_state: 'set' }),
    prov({ id: 'runpod', title: 'RunPod', kind: 'runpod', key: 'RUNPOD_API_KEY', key_state: 'none', source: 'shared' }),
  ],
  services: [
    svc({ id: 'tts', title: 'Speech', charge: 'unit', unit: 'characters', per: 1000, price: 0.3, provider: 'speechco' }),
    svc({ id: 'gpu4090', title: 'RTX pod', price: 0.69, provider: 'runpod', gpu: { type: 'NVIDIA GeForce RTX 4090', count: 1 } }),
    svc({ id: 'maps', title: 'Maps', price: 1 }),
  ],
  errors: [],
})
const useProviders = () => {
  vi.mocked(api.services).mockResolvedValue(withProviders())
  useServices.setState({ data: withProviders(), error: null })
}
const row = (id: string) => screen.getByTestId(`service-${id}`)

beforeEach(() => {
  for (const fn of Object.values(api)) (fn as ReturnType<typeof vi.fn>).mockReset()
  vi.mocked(api.services).mockResolvedValue(payload())
  useServices.setState({ data: payload(), error: null })
})
afterEach(cleanup)

describe('ServicesTab', () => {
  it('services tab lists services with charge and price', () => {
    render(<ServicesTab />)
    expect(within(row('gpu')).getByText('GPU pod')).toBeTruthy()
    expect(within(row('gpu')).getByText('per hour')).toBeTruthy()
    expect(within(row('gpu')).getByText('0.40')).toBeTruthy()
    expect(within(row('gpu')).getByText('shared')).toBeTruthy()
    expect(within(row('tts')).getByText('per 1000 characters')).toBeTruthy()
    expect(within(row('tts')).getByText('this machine')).toBeTruthy()
    expect(within(row('tts')).getByText('key set')).toBeTruthy()
    expect(within(row('maps')).getByText('no key')).toBeTruthy()
  })

  it('unpriced service shows —', () => {
    render(<ServicesTab />)
    expect(within(row('maps')).getByText('—')).toBeTruthy()
  })

  it('add a unit service puts it to local by default', async () => {
    vi.mocked(api.putService).mockResolvedValue(payload())
    render(<ServicesTab />)
    await userEvent.click(screen.getByRole('button', { name: '+ Service' }))
    await userEvent.type(screen.getByLabelText('Id'), 'ocr')
    await userEvent.type(screen.getByLabelText('Title'), 'OCR')
    await userEvent.selectOptions(screen.getByLabelText('Charge'), 'unit')
    await userEvent.type(screen.getByLabelText('Unit'), 'pages')
    await userEvent.clear(screen.getByLabelText('Per'))
    await userEvent.type(screen.getByLabelText('Per'), '100')
    await userEvent.type(screen.getByLabelText('Price'), '1.5')
    await userEvent.type(screen.getByLabelText('Key name'), 'OCR_KEY')
    await userEvent.click(screen.getByRole('button', { name: 'Save service' }))
    expect(api.putService).toHaveBeenCalledWith('ocr', {
      title: 'OCR',
      charge: 'unit',
      unit: 'pages',
      per: 100,
      price: 1.5,
      key: 'OCR_KEY',
      provider: null,
      gpu: null,
      sites: [],
      file: 'local',
      create: true,
    })
  })

  it("edits a service's sites and saves them one per line", async () => {
    vi.mocked(api.putService).mockResolvedValue(payload())
    render(<ServicesTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit gpu' }))
    await userEvent.type(screen.getByLabelText('Sites'), 'a.example.com{Enter}*.b.example.org')
    await userEvent.click(screen.getByRole('button', { name: 'Save service' }))
    expect(vi.mocked(api.putService).mock.calls[0][1].sites).toEqual(['a.example.com', '*.b.example.org'])
  })

  it('unit fields hidden for hour', async () => {
    render(<ServicesTab />)
    await userEvent.click(screen.getByRole('button', { name: '+ Service' }))
    expect(screen.queryByLabelText('Unit')).toBeNull()
    expect(screen.queryByLabelText('Per')).toBeNull()
    await userEvent.selectOptions(screen.getByLabelText('Charge'), 'unit')
    expect(screen.getByLabelText('Unit')).toBeTruthy()
    expect(screen.getByLabelText('Per')).toBeTruthy()
  })

  it('key field is write-only and cleared after save', async () => {
    vi.mocked(api.putServiceKey).mockResolvedValue(payload())
    render(<ServicesTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit tts' }))
    const field = screen.getByLabelText('Key value') as HTMLInputElement
    expect(field.type).toBe('password')
    await userEvent.type(field, 'sekret')
    await userEvent.click(screen.getByRole('button', { name: 'Save key' }))
    expect(api.putServiceKey).toHaveBeenCalledWith('tts', 'sekret')
    expect((screen.getByLabelText('Key value') as HTMLInputElement).value).toBe('')
    expect(document.body.innerHTML).not.toContain('sekret')
    await userEvent.click(screen.getByRole('button', { name: 'Forget' }))
    expect(api.deleteServiceKey).toHaveBeenCalledWith('tts')
  })

  it('delete asks and can forget the key', async () => {
    vi.mocked(api.deleteService).mockResolvedValue(payload())
    render(<ServicesTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Delete tts' }))
    expect(api.deleteService).not.toHaveBeenCalled()
    await userEvent.click(screen.getByLabelText('forget its key too'))
    await userEvent.click(screen.getByRole('button', { name: 'Confirm delete' }))
    expect(api.deleteService).toHaveBeenCalledWith('tts', true)
    // a service without a key name offers no checkbox, and Cancel sends nothing
    await userEvent.click(screen.getByRole('button', { name: 'Delete gpu' }))
    expect(screen.queryByLabelText('forget its key too')).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(api.deleteService).toHaveBeenCalledTimes(1)
  })

  it('drift shows reload', async () => {
    vi.mocked(api.deleteService).mockRejectedValue(new ApiError(409, 'config/services.yaml changed on disk; reload Settings'))
    vi.mocked(api.reloadServices).mockResolvedValue(payload())
    render(<ServicesTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Delete gpu' }))
    await userEvent.click(screen.getByRole('button', { name: 'Confirm delete' }))
    expect((await screen.findByRole('alert')).textContent).toContain('changed on disk')
    await userEvent.click(screen.getByRole('button', { name: 'Reload' }))
    expect(api.reloadServices).toHaveBeenCalled()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('a provider with a pod running says so when deleted', async () => {
    useProviders()
    vi.mocked(api.deleteServiceProvider).mockRejectedValue(new ApiError(409, 'runpod has a pod running; stop it first'))
    render(<ServicesTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Delete provider runpod' }))
    await userEvent.click(screen.getByRole('button', { name: 'Confirm delete' }))
    expect((await screen.findByRole('alert')).textContent).toContain('runpod has a pod running; stop it first')
    expect(screen.queryByRole('button', { name: 'Reload' })).toBeNull()
  })

  it('a first-load failure shows Retry', async () => {
    useServices.setState({ data: null, error: null })
    vi.mocked(api.services).mockRejectedValueOnce(new ApiError(500, 'down'))
    render(<ServicesTab />)
    expect((await screen.findByRole('alert')).textContent).toContain('down')
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByTestId('service-gpu')).toBeTruthy()
  })

  it('groups services under their provider', () => {
    useProviders()
    render(<ServicesTab />)
    const sp = screen.getByTestId('provider-speechco')
    expect(within(sp).getByText('SpeechCo')).toBeTruthy()
    expect(within(sp).getByText('plain')).toBeTruthy()
    expect(within(sp).getByText('this machine')).toBeTruthy()
    expect(within(sp).getByText('key set')).toBeTruthy()
    expect(within(sp).getByTestId('service-tts')).toBeTruthy()
    const rp = screen.getByTestId('provider-runpod')
    expect(within(rp).getByText('RunPod', { selector: '.settings-chip' })).toBeTruthy()
    expect(within(rp).getAllByText('shared').length).toBeGreaterThan(0)
    expect(within(rp).getByText('no key')).toBeTruthy()
    expect(within(rp).getByTestId('service-gpu4090')).toBeTruthy()
    expect(within(rp).queryByTestId('service-tts')).toBeNull()
    const none = screen.getByTestId('provider-none')
    expect(within(none).getByText('No provider')).toBeTruthy()
    expect(within(none).getByTestId('service-maps')).toBeTruthy()
    expect(within(none).queryByTestId('service-tts')).toBeNull()
  })

  it('provider key is write-only', async () => {
    useProviders()
    vi.mocked(api.putServiceProviderKey).mockResolvedValue(withProviders())
    render(<ServicesTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit provider speechco' }))
    const field = screen.getByLabelText('Key value') as HTMLInputElement
    expect(field.type).toBe('password')
    await userEvent.type(field, 'sekret')
    await userEvent.click(screen.getByRole('button', { name: 'Save key' }))
    expect(api.putServiceProviderKey).toHaveBeenCalledWith('speechco', 'sekret')
    expect((screen.getByLabelText('Key value') as HTMLInputElement).value).toBe('')
    expect(document.body.innerHTML).not.toContain('sekret')
    await userEvent.click(screen.getByRole('button', { name: 'Forget' }))
    expect(api.deleteServiceProviderKey).toHaveBeenCalledWith('speechco')
  })

  it('a service under a provider has no key field', async () => {
    useProviders()
    render(<ServicesTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit tts' }))
    expect(screen.queryByLabelText('Key value')).toBeNull()
    expect(screen.queryByLabelText('Key name')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Save key' })).toBeNull()
  })

  it('runpod service form asks for gpu not unit', async () => {
    useProviders()
    vi.mocked(api.putService).mockResolvedValue(withProviders())
    render(<ServicesTab />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit gpu4090' }))
    expect((screen.getByLabelText('GPU type') as HTMLInputElement).value).toBe('NVIDIA GeForce RTX 4090')
    expect((screen.getByLabelText('GPU count') as HTMLInputElement).value).toBe('1')
    expect(screen.queryByLabelText('Unit')).toBeNull()
    expect(screen.queryByLabelText('Per')).toBeNull()
    expect(screen.queryByLabelText('Charge')).toBeNull()
    await userEvent.clear(screen.getByLabelText('GPU count'))
    await userEvent.type(screen.getByLabelText('GPU count'), '2')
    await userEvent.click(screen.getByRole('button', { name: 'Save service' }))
    expect(api.putService).toHaveBeenCalledWith('gpu4090', {
      title: 'RTX pod',
      charge: 'hour',
      unit: null,
      per: 1,
      price: 0.69,
      key: null,
      provider: 'runpod',
      sites: [],
      gpu: { type: 'NVIDIA GeForce RTX 4090', count: 2 },
      file: 'shared',
      create: false,
    })
  })

  it('adds a provider', async () => {
    vi.mocked(api.putServiceProvider).mockResolvedValue(withProviders())
    render(<ServicesTab />)
    await userEvent.click(screen.getByRole('button', { name: '+ Provider' }))
    await userEvent.type(screen.getByLabelText('Id'), 'runpod')
    await userEvent.selectOptions(screen.getByLabelText('Kind'), 'runpod')
    await userEvent.type(screen.getByLabelText('Key name'), 'RUNPOD_API_KEY')
    await userEvent.click(screen.getByRole('button', { name: 'Save provider' }))
    expect(api.putServiceProvider).toHaveBeenCalledWith('runpod', {
      title: '',
      kind: 'runpod',
      key: 'RUNPOD_API_KEY',
      file: 'local',
      create: true,
    })
  })
})
