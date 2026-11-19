import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { services: vi.fn(), putService: vi.fn() } }
})
vi.mock('../components/settings/SettingsWindow', () => ({
  SettingsWindow: ({ initialTab }: { initialTab?: string }) => <div role="dialog">settings window on {initialTab}</div>,
}))

import { api } from '../api/client'
import { NO_SERVICE_PRICE_NOTE, ServiceDetails } from '../components/ServiceDetails'
import { useServices } from '../store/services'
import type { ServiceEntry, ServicesResponse } from '../types'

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
    svc({ id: 'pdf-parse', title: 'PDF parsing', charge: 'unit', unit: 'page', per: 1000, price: 1.5, key: 'PDF_KEY', key_state: 'set', source: 'local' }),
    svc({ id: 'speech', title: 'Speech' }),
    svc({ id: 'maps', title: 'Maps', charge: 'unit', unit: 'request', price: 0.005, key: 'MAPS_KEY', key_state: 'none' }),
  ],
  providers: [],
  errors: [],
})
const card = (id: string) => within(screen.getByTestId(`service-card-${id}`))

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.services).mockResolvedValue(payload())
  useServices.setState({ data: payload(), error: null })
})
afterEach(cleanup)

describe('ServiceDetails', () => {
  it('service details shows price and key state', () => {
    render(<ServiceDetails ids={['pdf-parse', 'maps']} locked={false} />)
    expect(card('pdf-parse').getByText('PDF parsing')).toBeInTheDocument()
    expect(card('pdf-parse').getByText('$1.50 per 1000 page')).toBeInTheDocument()
    expect(card('pdf-parse').getByText('key set')).toBeInTheDocument()
    expect(card('maps').getByText('$0.005 per request')).toBeInTheDocument()
    expect(card('maps').getByText('no key')).toBeInTheDocument()
    expect(screen.queryByRole('spinbutton')).toBeNull()
    expect(screen.queryByText(NO_SERVICE_PRICE_NOTE)).toBeNull()
  })

  it('unpriced service shows the warning and a price input', () => {
    render(<ServiceDetails ids={['speech']} locked={false} />)
    expect(card('speech').getByText('No price for this service. Its use is counted as $0 until it has one.')).toBeInTheDocument()
    expect(card('speech').getByText('no key needed')).toBeInTheDocument()
    expect(card('speech').getByLabelText('Speech price')).toBeInTheDocument()
    expect(card('speech').getByRole('button', { name: 'Save price' })).toBeInTheDocument()
  })

  it("save price puts to the service's file", async () => {
    vi.mocked(api.putService).mockResolvedValue(payload())
    render(<ServiceDetails ids={['speech']} locked={false} />)
    await userEvent.type(screen.getByLabelText('Speech price'), '0.3{Enter}')
    await userEvent.click(screen.getByRole('button', { name: 'Save price' }))
    expect(api.putService).toHaveBeenCalledWith('speech', {
      title: 'Speech',
      charge: 'hour',
      unit: null,
      per: 1,
      price: 0.3,
      key: null,
      provider: null,
      gpu: null,
      sites: [],
      file: 'shared',
    })
  })

  it('open in Settings opens the window on Services', async () => {
    render(<ServiceDetails ids={['speech']} locked={false} />)
    await userEvent.click(screen.getByRole('button', { name: 'open in Settings' }))
    expect(screen.getByRole('dialog')).toHaveTextContent('settings window on services')
  })

  it('locked disables the price input and Save price', () => {
    render(<ServiceDetails ids={['speech']} locked />)
    expect(screen.getByLabelText('Speech price')).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Save price' })).toBeDisabled()
  })

  it('a service missing from Settings says its use counts as $0', () => {
    render(<ServiceDetails ids={['gone']} locked={false} />)
    expect(card('gone').getByText('Not in Settings → Services: its use is counted as $0.')).toBeInTheDocument()
    expect(card('gone').getByRole('button', { name: 'open in Settings' })).toBeInTheDocument()
  })

  it('loads the services when the store is empty', () => {
    useServices.setState({ data: null, error: null })
    render(<ServiceDetails ids={['speech']} locked={false} />)
    expect(api.services).toHaveBeenCalled()
  })
})
