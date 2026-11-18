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
import { useWorkflow } from '../store/workflow'
import type { ServicesResponse } from '../types'

const services = (): ServicesResponse => ({
  services: [
    { id: 'pdf-parse', title: 'PDF parsing', charge: 'unit', unit: 'page', per: 1000, price: 1.5, key: null, source: 'shared', key_state: 'not_needed' },
    { id: 'gpu', title: 'GPU pod', charge: 'hour', unit: null, per: 1, price: 0.4, key: null, source: 'shared', key_state: 'not_needed' },
  ],
  providers: [],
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
    expect(screen.getByText('gone: 3, $0.00 (not in Settings)')).toBeInTheDocument()
    expect(screen.getByText('spend refused: maps is not declared by this node')).toBeInTheDocument()
    // the lines sit under their node, not under another one
    const rows = screen.getAllByRole('row').map((r) => r.textContent)
    const pdf = rows.findIndex((t) => t?.startsWith('Parse PDF'))
    const draft = rows.findIndex((t) => t?.startsWith('Draft'))
    const line = rows.findIndex((t) => t?.includes('pdf-parse: 340 page'))
    expect(pdf).toBeLessThan(line)
    expect(line).toBeLessThan(draft)
  })

  it('a node stopped mid-run, with no timeline row, still shows its spend and warnings', () => {
    useWorkflow.setState({ workflow: { slug: 'wf', name: 'wf', nodes: [{ id: 'ocr', type: 'lib:ocr@1', title: 'OCR pages', position: { x: 0, y: 0 }, config: {} }], edges: [] } as never })
    useRun.setState({
      ...initialRunData(),
      status: 'stopped',
      cost: 0.3,
      nodes: { ocr: { status: 'idle', iteration: 1, chunks: '', cost: 0.3, tokens: 0 } },
      services: { ocr: { 'pdf-parse': { quantity: 200, cost: 0.3 } } },
      warnings: { ocr: ['speech: no price; counted as $0'], lost: ['lost: a warning from a node with nothing else'] },
    })
    render(<CostTab />)
    const rows = screen.getAllByRole('row').map((r) => r.textContent)
    expect(rows).toContain('OCR pages00$0.30')
    expect(screen.getByText('pdf-parse: 200 page, $0.30')).toBeInTheDocument()
    expect(screen.getByText('speech: no price; counted as $0')).toBeInTheDocument()
    expect(rows).toContain('lost00$0.00')
    expect(screen.getByText('lost: a warning from a node with nothing else')).toBeInTheDocument()
  })

  it('a node still running its first iteration shows as running', () => {
    useRun.setState({
      ...initialRunData(),
      status: 'running',
      nodes: { pdf: { status: 'running', iteration: 1, chunks: '', cost: 0.15 } },
      services: { pdf: { 'pdf-parse': { quantity: 100, cost: 0.15 } } },
    })
    render(<CostTab />)
    expect(screen.getAllByRole('row').map((r) => r.textContent)).toContain('pdfrunning0$0.15')
  })

  it('loads the services for their units when the store is empty', () => {
    useServices.setState({ data: null, error: null })
    render(<CostTab />)
    expect(api.services).toHaveBeenCalled()
  })
})
