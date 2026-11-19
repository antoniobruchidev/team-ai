import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it } from 'vitest'

import TestResults from '../components/TestResults'
import type { TestReached, TestRecord } from '../types'
// What HostProxy.reached() returns, checked against a real proxy by backend/tests/sandbox/test_hostproxy.py.
import proxyReached from './fixtures/proxy-reached.json'

const REACHED: TestReached[] = proxyReached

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

  it('lists the files the node wrote to scratch, per port, with sizes', () => {
    const t = record({
      written: {
        out_dir: [{ name: 'a.txt', size: 5 }, { name: 'b.bin', size: 2048 }, { more: 3 }],
        empty: [],
      },
    })
    render(<TestResults test={t} />)
    const w = within(screen.getByTestId('tr-written'))
    expect(w.getByText('Wrote to scratch (deleted after the test)')).toBeInTheDocument()
    const port = within(screen.getByTestId('tr-written-out_dir'))
    expect(port.getByText('a.txt')).toBeInTheDocument()
    expect(port.getByText(/5 B/)).toBeInTheDocument()
    expect(port.getByText(/2\.0 KB/)).toBeInTheDocument()
    expect(port.getByText('and 3 more')).toBeInTheDocument()
    expect(within(screen.getByTestId('tr-written-empty')).getByText('nothing written')).toBeInTheDocument()
  })

  it('lists written files of a test that ended in error', () => {
    render(<TestResults test={record({ status: 'error', error: 'boom', written: { d: [{ name: 'a', size: 1 }] } })} />)
    expect(within(screen.getByTestId('tr-written-d')).getByText('a')).toBeInTheDocument()
  })

  it('shows no written list when the test wrote nothing or recorded none', () => {
    render(<TestResults test={record({ written: {} })} />)
    expect(screen.queryByTestId('tr-written')).toBeNull()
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
        { output: '(sites)', expected: { equals: [] }, actual: ['a.example.com', 'example.org'], ok: false },
      ],
      reached: REACHED,
    })
    render(<TestResults test={t} />)
    expect(screen.getByText('Reached')).toBeInTheDocument()
    const good = screen.getByTestId('tr-site-example.com')
    expect(good).toHaveTextContent('example.com 2 connections, up 9 B, down 9 B (refused 1 time)')
    expect(within(good).queryByLabelText('unexpected')).toBeNull()
    for (const host of ['a.example.com', 'example.org']) {
      const bad = screen.getByTestId(`tr-site-${host}`)
      expect(bad).toHaveTextContent(`${host} refused 1 time`)
      expect(bad).not.toHaveTextContent(/connections|undefined|NaN/)
      expect(within(bad).getByLabelText('unexpected')).toBeInTheDocument()
    }
    expect(screen.getByText('Failed: 2/2')).toBeInTheDocument() // the sites check is not an output
  })

  it('counts refusals in the plural', () => {
    render(<TestResults test={record({ reached: [{ host: 'example.net', refused: 3 }] })} />)
    expect(screen.getByTestId('tr-site-example.net')).toHaveTextContent('example.net refused 3 times')
  })

  it("says why the sites were not recorded when the test was granted this machine's", () => {
    render(<TestResults test={record({ reached: null, granted: { lan: false, host_ports: [11434] } })} />)
    expect(screen.getByText("not recorded: home network or this machine's ports granted")).toBeInTheDocument()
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
