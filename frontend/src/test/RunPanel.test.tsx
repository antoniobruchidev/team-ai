import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import RunPanel from '../components/RunPanel'
import { initialRunData, useRun } from '../store/run'
import { useWorkflow } from '../store/workflow'
import type { RunRecord } from '../types'

const apply = vi.fn()
const run = (rev: number) => ({ id: 'run-abc123', workflow_snapshot: { revision: rev } }) as unknown as RunRecord
const btn = () => screen.getByRole('button', { name: 'Apply current graph to this run' }) as HTMLButtonElement

beforeEach(() => {
  vi.clearAllMocks()
  useWorkflow.setState({ revision: 2 })
  useRun.setState({ ...initialRunData(), run: run(1), status: 'running', apply })
})

describe('RunPanel apply button', () => {
  it('is enabled when the graph is newer than the run snapshot and applies on click', async () => {
    render(<RunPanel />)
    expect(btn().disabled).toBe(false)
    await userEvent.click(btn())
    expect(apply).toHaveBeenCalled()
  })

  it('is disabled when the run snapshot is current', () => {
    useRun.setState({ run: run(2) })
    render(<RunPanel />)
    expect(btn().disabled).toBe(true)
  })

  it('is disabled when the run is not live', () => {
    useRun.setState({ status: 'completed' })
    render(<RunPanel />)
    expect(btn().disabled).toBe(true)
  })
})
