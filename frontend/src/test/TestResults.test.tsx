import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it } from 'vitest'

import TestResults from '../components/TestResults'
import type { TestRecord } from '../types'

afterEach(cleanup)

export const record = (over: Partial<TestRecord> = {}): TestRecord => ({
  id: 7,
  workflow_slug: 'wf',
  body: {
    target: { library: { name: 'shout', version: 1 } },
    inputs: { text: 'hi' },
    expected: { out: { equals: 3 }, label: { contains: 'ok' } },
    config: {},
  },
  spec_hash: 'h',
  status: 'passed',
  run_id: 'r1',
  outputs: { out: 3, label: 'all ok' },
  checks: [
    { output: 'out', expected: { equals: 3 }, actual: 3, ok: true, note: '' },
    { output: 'label', expected: { contains: 'ok' }, actual: 'all ok', ok: true, note: '' },
  ],
  reached: [],
  log: 'line one\nline two',
  error: null,
  cost: 0.5,
  created: 1,
  decided_at: null,
  via: null,
  finished_at: 2,
  ...over,
})

describe('TestResults', () => {
  it("shows each output's rule, actual value and match", () => {
    render(<TestResults test={record()} />)
    expect(screen.getByText('Passed: 2/2 outputs as expected')).toBeInTheDocument()
    const out = within(screen.getByTestId('tr-out-out'))
    expect(out.getByText('equals 3')).toBeInTheDocument()
    expect(out.getByText('3')).toBeInTheDocument()
    expect(out.getByLabelText('matched')).toBeInTheDocument()
    expect(within(screen.getByTestId('tr-out-label')).getByText('contains "ok"')).toBeInTheDocument()
  })

  it('marks a failed output and counts it', () => {
    const t = record({
      status: 'failed',
      checks: [
        { output: 'out', expected: { equals: 3 }, actual: 4, ok: false, note: 'not equal' },
        { output: 'label', expected: { matches: '^v\\d+$' }, actual: 'v1', ok: true },
        { output: '(sites)', expected: { equals: [] }, actual: ['evil.example.com'], ok: false },
      ],
      body: { ...record().body, expected: { out: { equals: 3 }, label: { matches: '^v\\d+$' } } },
    })
    render(<TestResults test={t} />)
    expect(screen.getByText('Failed: 1/2')).toBeInTheDocument()
    expect(within(screen.getByTestId('tr-out-out')).getByLabelText('did not match')).toBeInTheDocument()
    expect(screen.getByText('matches ^v\\d+$')).toBeInTheDocument()
  })

  it('folds a long value', async () => {
    const long = 'x'.repeat(300) + 'THE-END'
    const t = record({
      checks: [{ output: 'out', expected: { present: true }, actual: long, ok: true }],
      body: { ...record().body, expected: { out: { present: true } } },
    })
    render(<TestResults test={t} />)
    const row = within(screen.getByTestId('tr-out-out'))
    expect(row.getByText('present')).toBeInTheDocument()
    expect(screen.queryByText(/THE-END/)).toBeNull()
    await userEvent.click(row.getByRole('button', { name: 'Show all' }))
    expect(screen.getByText(/THE-END/)).toBeInTheDocument()
  })

  it('lists the sites reached and marks an unexpected one', () => {
    const t = record({
      status: 'failed',
      body: { ...record().body, sites: ['api.example.com'] },
      checks: [
        { output: 'out', expected: { equals: 3 }, actual: 3, ok: true },
        { output: 'label', expected: { contains: 'ok' }, actual: 'ok', ok: true },
        { output: '(sites)', expected: { equals: [] }, actual: ['evil.example.org'], ok: false },
      ],
      reached: [
        { host: 'api.example.com', connections: 2, bytes_up: 100, bytes_down: 2048 },
        { host: 'evil.example.org', connections: 1, bytes_up: 0, bytes_down: 0, refused: true },
      ],
    })
    render(<TestResults test={t} />)
    expect(screen.getByText('Reached')).toBeInTheDocument()
    const good = within(screen.getByTestId('tr-site-api.example.com'))
    expect(good.getByText(/2 connections/)).toBeInTheDocument()
    expect(good.queryByLabelText('unexpected')).toBeNull()
    const bad = within(screen.getByTestId('tr-site-evil.example.org'))
    expect(bad.getByText('refused')).toBeInTheDocument()
    expect(bad.getByLabelText('unexpected')).toBeInTheDocument()
    expect(screen.getByText('Failed: 2/2')).toBeInTheDocument() // the sites check is not an output
  })

  it('says when the reached sites were not recorded', () => {
    render(<TestResults test={record({ reached: null })} />)
    expect(screen.getByText('not recorded: approved network')).toBeInTheDocument()
  })

  it('folds the log and shows the cost', async () => {
    render(<TestResults test={record()} />)
    expect(screen.getByText('Cost: $0.50')).toBeInTheDocument()
    expect(screen.getByText('Log').closest('details')).not.toHaveAttribute('open')
  })
})
