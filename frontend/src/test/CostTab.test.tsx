import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { services: vi.fn() } }
})

import { api } from '../api/client'
import CostTab from '../components/runpanel/CostTab'
import { initialRunData, useRun } from '../store/run'
import { useServices } from '../store/services'
import type { ServicesResponse } from '../types'

const services = (): ServicesResponse => ({
  services: [
    { id: 'pdf-parse', title: 'PDF parsing', charge: 'unit', unit: 'page', per: 1000, price: 1.5, key: null, source: 'shared', key_state: 'not_needed' },
    { id: 'gpu', title: 'GPU pod', charge: 'hour', unit: null, per: 1, price: 0.4, key: null, source: 'shared', key_state: 'not_needed' },
  ],
  errors: [],
})

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.services).mockResolvedValue(services())
  useServices.setState({ data: services(), error: null })
  useRun.setState({
    ...initialRunData(),
    cost: 0.73,
    timeline: [
      { nodeId: 'pdf', title: 'Parse PDF', iteration: 1, status: 'done', durationMs: 10, cost: 0.71 },
      { nodeId: 'draft', title: 'Draft', iteration: 1, status: 'done', durationMs: 10, cost: 0.02, tokens: 30 },
    ],
    services: {
      pdf: { 'pdf-parse': { quantity: 340, cost: 0.51 }, gpu: { quantity: 0.5, cost: 0.2 }, gone: { quantity: 3, cost: 0 } },
    },
    warnings: { pdf: ['spend refused: maps is not declared by this node'] },
  })
})
afterEach(cleanup)

describe('CostTab', () => {
  it('cost tab shows service lines and warnings', () => {
    render(<CostTab />)
    expect(screen.getByText('pdf-parse: 340 page, $0.51')).toBeInTheDocument()
    expect(screen.getByText('gpu: 0.5 hour, $0.20')).toBeInTheDocument()
    expect(screen.getByText('gone: 3, $0.00')).toBeInTheDocument()
    expect(screen.getByText('spend refused: maps is not declared by this node')).toBeInTheDocument()
    // the lines sit under their node, not under another one
    const rows = screen.getAllByRole('row').map((r) => r.textContent)
    const pdf = rows.findIndex((t) => t?.startsWith('Parse PDF'))
    const draft = rows.findIndex((t) => t?.startsWith('Draft'))
    const line = rows.findIndex((t) => t?.includes('pdf-parse: 340 page'))
    expect(pdf).toBeLessThan(line)
    expect(line).toBeLessThan(draft)
  })

  it('loads the services for their units when the store is empty', () => {
    useServices.setState({ data: null, error: null })
    render(<CostTab />)
    expect(api.services).toHaveBeenCalled()
  })
})
