import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import OperatorBody from '../components/nodes/OperatorBody'
import { useOperator } from '../store/operator'
import { initialRunData, useRun } from '../store/run'
import { useWorkflow } from '../store/workflow'
import type { OperatorStatus, Workflow } from '../types'

const status = (patch: Partial<OperatorStatus> = {}): OperatorStatus => ({
  mode: 'edit',
  wake_on_run_end: false,
  state: 'stopped',
  pid: null,
  session_id: null,
  started_at: null,
  pending_wakes: 0,
  ...patch,
})
const outputs = [{ name: 'answer', type: 'any', required: false, many: false }]

const setMode = vi.fn()
const start = vi.fn()
const emit = vi.fn().mockResolvedValue(true)
const done = vi.fn().mockResolvedValue(true)

beforeEach(() => {
  vi.clearAllMocks()
  emit.mockResolvedValue(true)
  useWorkflow.setState({ workflow: { slug: 'wf' } as Workflow })
  useOperator.setState({ status: status(), error: null, paneOpen: false, setMode, start, stop: vi.fn() })
  useRun.setState({ ...initialRunData(), emit, done })
})

describe('OperatorBody', () => {
  it('offers Start operator when stopped', async () => {
    render(<OperatorBody outputs={outputs} />)
    expect(screen.getByText('stopped')).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: 'Start operator' }))
    expect(start).toHaveBeenCalledWith('wf')
  })

  it('shows Stop operator and the state when running', () => {
    useOperator.setState({ status: status({ state: 'busy' }) })
    render(<OperatorBody outputs={outputs} />)
    expect(screen.getByText('busy')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Stop operator' })).toBeTruthy()
  })

  it('mode switch marks the current mode and calls setMode', async () => {
    render(<OperatorBody outputs={outputs} />)
    expect(screen.getByRole('button', { name: 'edit' }).getAttribute('aria-pressed')).toBe('true')
    expect(screen.getByText('Operator may change and run the graph.')).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: 'monitor' }))
    expect(setMode).toHaveBeenCalledWith('wf', 'monitor')
  })

  it('states in one sentence how hard the mode switch is in 2a', () => {
    render(<OperatorBody outputs={outputs} />)
    expect(
      screen.getByText(
        'In 2a the operator runs as your OS user: a session that deliberately reads the owner token past its deny rules becomes the owner.',
      ),
    ).toBeTruthy()
  })

  it('describes monitor mode and shows pending wakes', () => {
    useOperator.setState({ status: status({ mode: 'monitor', pending_wakes: 2 }) })
    render(<OperatorBody outputs={outputs} />)
    expect(screen.getByText('Operator may only watch and report.')).toBeTruthy()
    expect(screen.getByText('pending wakes: 2')).toBeTruthy()
  })

  it('Open terminal toggles the pane', async () => {
    render(<OperatorBody outputs={outputs} />)
    await userEvent.click(screen.getByRole('button', { name: 'Open terminal' }))
    expect(useOperator.getState().paneOpen).toBe(true)
  })

  it('answers an open wake with Emit and ends it with Done', async () => {
    useRun.setState({ openWakes: [{ port: 'question', iteration: 1, value: 'ok?' }] })
    render(<OperatorBody outputs={outputs} />)
    expect(screen.getByText('question · 1')).toBeTruthy()
    await userEvent.type(screen.getByLabelText('answer'), 'yes')
    await userEvent.click(screen.getByRole('button', { name: 'Emit answer' }))
    expect(emit).toHaveBeenCalledWith('answer', 'yes')
    await userEvent.click(screen.getByRole('button', { name: 'Done' }))
    expect(done).toHaveBeenCalled()
  })

  it('keeps the draft when the emit fails', async () => {
    emit.mockResolvedValue(false)
    useRun.setState({ openWakes: [{ port: 'question', iteration: 1, value: 'ok?' }] })
    render(<OperatorBody outputs={outputs} />)
    await userEvent.type(screen.getByLabelText('answer'), 'yes')
    await userEvent.click(screen.getByRole('button', { name: 'Emit answer' }))
    expect((screen.getByLabelText('answer') as HTMLInputElement).value).toBe('yes')
  })

  it('clears the draft after a successful emit', async () => {
    useRun.setState({ openWakes: [{ port: 'question', iteration: 1, value: 'ok?' }] })
    render(<OperatorBody outputs={outputs} />)
    await userEvent.type(screen.getByLabelText('answer'), 'yes')
    await userEvent.click(screen.getByRole('button', { name: 'Emit answer' }))
    expect((screen.getByLabelText('answer') as HTMLInputElement).value).toBe('')
  })

  it('keeps inputs in monitor mode with an owner caption', () => {
    useOperator.setState({ status: status({ mode: 'monitor' }) })
    useRun.setState({ openWakes: [{ port: 'q', iteration: 1, value: null }] })
    render(<OperatorBody outputs={outputs} />)
    expect(screen.getByText('Answering as owner')).toBeTruthy()
    expect(screen.getByLabelText('answer')).toBeTruthy()
  })

  it('shows no wake controls without open wakes', () => {
    render(<OperatorBody outputs={outputs} />)
    expect(screen.queryByRole('button', { name: 'Done' })).toBeNull()
  })
})
