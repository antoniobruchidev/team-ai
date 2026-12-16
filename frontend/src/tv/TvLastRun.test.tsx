import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { setTvData } from '../api/client'
import { initialRunData, useRun } from '../store/run'
import { useWorkflow } from '../store/workflow'
import type { LastRun, Workflow } from '../types'
import TvLastRun from './TvLastRun'

const last: LastRun = {
  run_id: 'r1234567890', iteration: 1, status: 'completed', started_at: 1, finished_at: 2,
  inputs: { prompt: 'a red fox' }, outputs: { text: 'a fox, drawn' }, error: null,
  logs: [{ ts: 1, level: 'info', message: 'secret log line' }],
  tool_calls: [{ tool: 'search', ts: 1, arguments: {}, outputs: { hit: 'x' } }],
  called_by: null,
} as unknown as LastRun

beforeEach(() => {
  useWorkflow.setState({ ...useWorkflow.getInitialState(), workflow: { slug: 'a', nodes: [] } as unknown as Workflow })
  useRun.setState({ ...initialRunData() })
})
afterEach(() => {
  cleanup()
  setTvData(null)
})

test('TvLastRun shows inputs and outputs, and no logs', async () => {
  const nodeLastRun = vi.fn(async () => last)
  setTvData({ nodeLastRun, blob: async () => ({ value: null }) })
  render(<TvLastRun nodeId="n1" />)
  await waitFor(() => expect(screen.getByText('Outputs')).toBeTruthy())
  expect(nodeLastRun).toHaveBeenCalledWith('a', 'n1')
  expect(screen.getByText('Inputs')).toBeTruthy()
  expect(screen.getByText('completed')).toBeTruthy()
  expect(document.body.textContent).toContain('a red fox')
  expect(document.body.textContent).toContain('a fox, drawn')
  expect(screen.queryByText('Log')).toBeNull()
  expect(document.body.textContent).not.toContain('secret log line')
  expect(screen.queryByText('Tool calls')).toBeNull()
  expect(document.querySelector('button')).toBeNull()
})

test('TvLastRun says No runs yet for a node that never ran', async () => {
  setTvData({ nodeLastRun: async () => null, blob: async () => ({ value: null }) })
  render(<TvLastRun nodeId="n1" />)
  await waitFor(() => expect(screen.getByText('No runs yet')).toBeTruthy())
})
