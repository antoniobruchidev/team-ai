import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { nodeLastRun: vi.fn(), blob: vi.fn(), provideInput: vi.fn() } }
})

import { api } from '../api/client'
import DisplayWindows from '../components/DisplayWindow'
import { initialRunData, useRun } from '../store/run'
import { useWindows } from '../store/windows'
import { useWorkflow } from '../store/workflow'
import type { LastRun } from '../types'

const T0 = 1_760_000_000
const lastRun = (markdown: unknown, extra: Partial<LastRun> = {}): LastRun => ({
  run_id: 'r1', iteration: 1, status: 'completed', started_at: T0, finished_at: T0 + 3,
  inputs: { markdown }, outputs: null, error: null, logs: [], tool_calls: [], called_by: null, ...extra,
})
const wfNode = (id: string, title: string, type = 'display') => ({ id, type, title, position: { x: 0, y: 0 }, config: {} })

beforeEach(() => {
  vi.mocked(api.nodeLastRun).mockReset().mockResolvedValue(lastRun('# Hi'))
  vi.mocked(api.blob).mockReset()
  useRun.setState(initialRunData())
  useWindows.setState({ displays: [], ticketsOpen: false })
  useWorkflow.setState({
    workflow: { slug: 'w', nodes: [wfNode('d1', 'Report'), wfNode('d2', 'Summary'), wfNode('t', 'Text', 'text')] } as never,
  })
})
afterEach(cleanup)

const finish = (nodeId: string, runId: string, iteration: number) =>
  act(() => {
    useRun.setState({
      run: { id: runId } as never,
      nodes: { [nodeId]: { status: 'done', iteration, chunks: '' } },
    })
  })

describe('Display windows', () => {
  it('titles an untitled node like its card: the type title, else the type', async () => {
    useWorkflow.setState({
      workflow: { slug: 'w', nodes: [wfNode('d1', ''), wfNode('d2', '')] } as never,
      registry: [{ name: 'display', title: 'Display' }] as never,
    })
    act(() => useWindows.getState().openDisplay('d1'))
    render(<DisplayWindows />)
    expect(await screen.findByRole('dialog', { name: 'Display' })).toBeInTheDocument()
    expect(screen.getByText('Display', { selector: '.fw-title' })).toBeInTheDocument()
    act(() => useWorkflow.setState({ registry: [] }))
    expect(await screen.findByRole('dialog', { name: 'display' })).toBeInTheDocument()
  })

  it('opens only on a click of a Display card', async () => {
    render(<DisplayWindows />)
    finish('d1', 'r1', 1) // a run finishing does not open it
    expect(screen.queryByRole('dialog')).toBeNull()
    act(() => useWindows.getState().openDisplay('d1'))
    expect(await screen.findByRole('dialog', { name: 'Report' })).toBeInTheDocument()
  })

  it('renders the last-run markdown with its time', async () => {
    act(() => useWindows.getState().openDisplay('d1'))
    render(<DisplayWindows />)
    expect(await screen.findByRole('heading', { name: 'Hi' })).toBeInTheDocument()
    expect(screen.getByText(new Date((T0 + 3) * 1000).toLocaleString())).toBeInTheDocument()
    expect(api.nodeLastRun).toHaveBeenCalledWith('w', 'd1')
  })

  it('loads a blob value without a click', async () => {
    vi.mocked(api.nodeLastRun).mockResolvedValue(lastRun({ $blob: 'b1', preview: '# Big', size: 9000 }))
    vi.mocked(api.blob).mockResolvedValue({ value: '# Big report' })
    act(() => useWindows.getState().openDisplay('d1'))
    render(<DisplayWindows />)
    expect(await screen.findByRole('heading', { name: 'Big report' })).toBeInTheDocument()
    expect(api.blob).toHaveBeenCalledWith('r1', 'b1')
  })

  it('shows a non-string value as JSON instead of crashing', async () => {
    vi.mocked(api.nodeLastRun).mockResolvedValue(lastRun({ a: 1 }))
    act(() => useWindows.getState().openDisplay('d1'))
    render(<DisplayWindows />)
    expect(await screen.findByText(/"a": 1/)).toBeInTheDocument()
  })

  it('refetches when the node finishes again in a live run, once per finish', async () => {
    act(() => useWindows.getState().openDisplay('d1'))
    render(<DisplayWindows />)
    await screen.findByRole('heading', { name: 'Hi' })
    vi.mocked(api.nodeLastRun).mockResolvedValue(lastRun('# Second', { run_id: 'r2' }))
    finish('d1', 'r2', 1)
    expect(await screen.findByRole('heading', { name: 'Second' })).toBeInTheDocument()
    expect(api.nodeLastRun).toHaveBeenCalledTimes(2)
    finish('d1', 'r2', 1) // same run and iteration: no loop
    await act(async () => {})
    expect(api.nodeLastRun).toHaveBeenCalledTimes(2)
  })

  it('says nothing to show yet when there is no last run', async () => {
    vi.mocked(api.nodeLastRun).mockResolvedValue(null)
    act(() => useWindows.getState().openDisplay('d1'))
    render(<DisplayWindows />)
    expect(await screen.findByText('Nothing to show yet: run the workflow.')).toBeInTheDocument()
  })

  it('keeps one window per node and several nodes open at once', async () => {
    render(<DisplayWindows />)
    act(() => {
      useWindows.getState().openDisplay('d1')
      useWindows.getState().openDisplay('d1')
      useWindows.getState().openDisplay('d2')
    })
    expect(useWindows.getState().displays).toEqual(['d1', 'd2'])
    expect(await screen.findAllByRole('dialog')).toHaveLength(2)
  })

  it('closes the window of a removed node and of a replaced workflow', async () => {
    act(() => {
      useWindows.getState().openDisplay('d1')
      useWindows.getState().openDisplay('d2')
    })
    render(<DisplayWindows />)
    await screen.findAllByRole('dialog')
    act(() => useWorkflow.setState({ workflow: { slug: 'w', nodes: [wfNode('d2', 'Summary')] } as never }))
    expect(useWindows.getState().displays).toEqual(['d2'])
    act(() => useWorkflow.setState({ workflow: { slug: 'other', nodes: [wfNode('d2', 'Summary')] } as never }))
    expect(useWindows.getState().displays).toEqual([])
  })

  it('does not refetch when the node leaves done', async () => {
    act(() => useWindows.getState().openDisplay('d1'))
    render(<DisplayWindows />)
    await screen.findByRole('heading', { name: 'Hi' })
    finish('d1', 'r1', 1)
    await act(async () => {})
    const calls = vi.mocked(api.nodeLastRun).mock.calls.length
    act(() => useRun.setState({ nodes: { d1: { status: 'running', iteration: 2, chunks: '' } } }))
    await act(async () => {})
    expect(api.nodeLastRun).toHaveBeenCalledTimes(calls)
  })

  it('retries while the last run is still the previous one', async () => {
    vi.useFakeTimers()
    try {
      act(() => useWindows.getState().openDisplay('d1'))
      render(<DisplayWindows />)
      await act(async () => {})
      vi.mocked(api.nodeLastRun).mockReset()
        .mockResolvedValueOnce(lastRun('# Old'))
        .mockResolvedValue(lastRun('# New', { run_id: 'r2' }))
      finish('d1', 'r2', 1)
      await act(async () => {})
      expect(screen.queryByRole('heading', { name: 'New' })).toBeNull()
      await act(async () => { await vi.advanceTimersByTimeAsync(250) })
      expect(screen.getByRole('heading', { name: 'New' })).toBeInTheDocument()
      expect(api.nodeLastRun).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it('collapses to its header, keeps the content, and marks a value that arrives meanwhile', async () => {
    act(() => useWindows.getState().openDisplay('d1'))
    render(<DisplayWindows />)
    await screen.findByRole('heading', { name: 'Hi' })
    const dialog = screen.getByRole('dialog')
    fireEvent.click(screen.getByRole('button', { name: 'Collapse' }))
    expect(dialog).toHaveClass('fw-collapsed')
    expect(screen.getByRole('heading', { name: 'Hi' })).toBeInTheDocument() // still mounted
    vi.mocked(api.nodeLastRun).mockResolvedValue(lastRun('# Second', { run_id: 'r2', finished_at: T0 + 60 }))
    finish('d1', 'r2', 1)
    await screen.findByRole('heading', { name: 'Second' })
    await waitFor(() => expect(dialog).toHaveClass('fw-marked')) // the dot comes one render after the value
    fireEvent.click(screen.getByRole('button', { name: 'Expand' }))
    expect(dialog).not.toHaveClass('fw-collapsed')
    expect(dialog).not.toHaveClass('fw-marked')
  })

  it('shows the waiting text with its buttons and sends the clicked label back', async () => {
    vi.mocked(api.provideInput).mockReset().mockResolvedValue({})
    act(() => useWindows.getState().openDisplay('d1'))
    render(<DisplayWindows />)
    await screen.findByRole('heading', { name: 'Hi' })
    act(() =>
      useRun.setState({
        run: { id: 'r1' } as never,
        pendingInput: { nodeId: 'd1', iteration: 1, prompt: '# Section 2', schema: { type: 'string', enum: ['previous', 'next'] } },
      }),
    )
    expect(screen.getByRole('heading', { name: 'Section 2' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'next' }))
    await act(async () => {})
    expect(api.provideInput).toHaveBeenCalledWith('r1', 'd1', 'next')
  })

  it('shows the error when the first fetch fails', async () => {
    vi.mocked(api.nodeLastRun).mockRejectedValue(new Error('boom'))
    act(() => useWindows.getState().openDisplay('d1'))
    render(<DisplayWindows />)
    expect(await screen.findByText(/boom/)).toBeInTheDocument()
  })
})
