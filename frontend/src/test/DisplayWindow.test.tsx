import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { nodeLastRun: vi.fn(), blob: vi.fn(), provideInput: vi.fn() } }
})

import { api, storageFileUrl, storageThumbUrl } from '../api/client'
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

  it('keeps the window of a Display inside a box, titled as the inner node', async () => {
    const inner = { nodes: [wfNode('d1', 'Review')], edges: [], inputs: [], outputs: [] }
    useWorkflow.setState({
      workflow: { slug: 'w', nodes: [{ ...wfNode('g1', 'Stills', 'group'), config: inner }] } as never,
    })
    act(() => useWindows.getState().openDisplay('g1.d1'))
    render(<DisplayWindows />)
    expect(await screen.findByRole('dialog', { name: 'Review' })).toBeInTheDocument()
    expect(api.nodeLastRun).toHaveBeenCalledWith('w', 'g1.d1')
    act(() => useWorkflow.setState({ workflow: { slug: 'w', nodes: [] } as never })) // the box is gone
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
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

  it('shows the markdown first, then the html frame', async () => {
    vi.mocked(api.nodeLastRun).mockResolvedValue(lastRun('# Hi', { inputs: { markdown: '# Hi', html: { $blob: 'h1', preview: '<p>', size: 9 } } }))
    vi.mocked(api.blob).mockResolvedValue({ value: '<p>page</p>' })
    act(() => useWindows.getState().openDisplay('d1'))
    render(<DisplayWindows />)
    const heading = await screen.findByRole('heading', { name: 'Hi' })
    const frame = await screen.findByTitle('Report')
    expect(frame.getAttribute('srcdoc')).toContain('<p>page</p>')
    expect(heading.compareDocumentPosition(frame) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('shows an html-only value as a frame, not as nothing to show', async () => {
    vi.mocked(api.nodeLastRun).mockResolvedValue(lastRun(null, { inputs: { html: '<p>only</p>' } }))
    act(() => useWindows.getState().openDisplay('d1'))
    render(<DisplayWindows />)
    expect((await screen.findByTitle('Report')).getAttribute('srcdoc')).toContain('<p>only</p>')
    expect(screen.queryByText(/Nothing to show yet/)).toBeNull()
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
        pendingInputs: [{ nodeId: 'd1', iteration: 1, prompt: '# Section 2', schema: { type: 'string', enum: ['previous', 'next'] } }],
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

  describe('clip', () => {
    const open = async (clip: unknown) => {
      vi.mocked(api.nodeLastRun).mockResolvedValue(lastRun('# Hi', { inputs: { markdown: '# Hi', clip } }))
      act(() => useWindows.getState().openDisplay('d1'))
      render(<DisplayWindows />)
      await screen.findByRole('heading', { name: 'Hi' })
    }
    const video = () => document.querySelector('video')

    it('plays a clip from the storage download URL, with the markdown below', async () => {
      await open({ storage: 'clips', path: '017-a.mp4' })
      const v = video()!
      expect(v).not.toBeNull()
      expect(v.getAttribute('src')).toBe(storageFileUrl('w', 'clips', '017-a.mp4'))
      expect(v).toHaveAttribute('controls')
      expect(v).toHaveAttribute('preload', 'none')
      await waitFor(() => expect(v).toHaveAttribute('poster', storageThumbUrl('w', 'clips', '017-a.mp4')))
      expect(v.compareDocumentPosition(screen.getByRole('heading', { name: 'Hi' })) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    })

    it('shows the waiting run\'s own clip, not the last finished one, above the verdict buttons', async () => {
      await open({ storage: 'clips', path: 'old.webm' }) // the previous take
      act(() =>
        useRun.setState({
          run: { id: 'r2' } as never,
          nodes: { d1: { status: 'waiting', iteration: 1, chunks: '', clip: { storage: 'clips', path: 'new.webm' } } },
          pendingInputs: [{ nodeId: 'd1', iteration: 1, prompt: '# Take', schema: { type: 'string', enum: ['keep', 'redo'] } }],
        }),
      )
      const btn = screen.getByRole('button', { name: 'keep' })
      await waitFor(() => expect(video()?.getAttribute('src')).toBe(storageFileUrl('w', 'clips', 'new.webm')))
      expect(video()!.compareDocumentPosition(btn) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    })

    it('shows the waiting run\'s own html below the prompt, not the last finished one', async () => {
      vi.mocked(api.nodeLastRun).mockResolvedValue(lastRun('# Old', { inputs: { markdown: '# Old', html: '<p>stale</p>' } }))
      act(() => useWindows.getState().openDisplay('d1'))
      render(<DisplayWindows />)
      await screen.findByTitle('Report') // the finished run's page, before the wait
      act(() =>
        useRun.setState({
          run: { id: 'r2' } as never,
          nodes: { d1: { status: 'waiting', iteration: 1, chunks: '', html: '<p>fresh</p>' } },
          pendingInputs: [{ nodeId: 'd1', iteration: 1, prompt: '# Take', schema: { type: 'string', enum: ['keep', 'redo'] } }],
        }),
      )
      const frame = await screen.findByTitle('Report')
      expect(frame.getAttribute('srcdoc')).toContain('<p>fresh</p>')
      expect(frame.getAttribute('srcdoc')).not.toContain('stale')
      const prompt = screen.getByRole('heading', { name: 'Take' })
      expect(prompt.compareDocumentPosition(frame) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    })

    it('shows an image and an audio player from a list, in order, dropping unsafe entries', async () => {
      await open([{ storage: 'clips', path: 'f.PNG' }, { storage: 'clips', path: 'a/s.wav' }, { storage: 'clips', path: '../x.png' }])
      const img = document.querySelector('img.dw-clip')!
      const au = document.querySelector('audio')!
      await waitFor(() => expect(img.getAttribute('src')).toBe(storageThumbUrl('w', 'clips', 'f.PNG')))
      fireEvent.click(img) // the full image loads on click
      expect(img.getAttribute('src')).toBe(storageFileUrl('w', 'clips', 'f.PNG'))
      expect(au.getAttribute('src')).toBe(storageFileUrl('w', 'clips', 'a/s.wav'))
      expect(au).toHaveAttribute('controls')
      expect(document.querySelectorAll('img.dw-clip, audio, video')).toHaveLength(2)
      expect(img.compareDocumentPosition(au) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    })

    it.each([
      ['dot-dot', { storage: 'clips', path: '../x.mp4' }],
      ['nested dot-dot', { storage: 'clips', path: 'a/../../x.mp4' }],
      ['absolute', { storage: 'clips', path: '/etc/x.mp4' }],
      ['backslash', { storage: 'clips', path: 'a\\b.mp4' }],
      ['scheme', { storage: 'clips', path: 'https://evil/x.mp4' }],
      ['NUL', { storage: 'clips', path: 'a\0.mp4' }],
      ['not media', { storage: 'clips', path: 'a.html' }],
      ['empty storage', { storage: '', path: 'a.mp4' }],
      ['storage with slash', { storage: 'a/b', path: 'a.mp4' }],
      ['storage dot-dot', { storage: '..', path: 'a.mp4' }],
      ['storage dot', { storage: '.', path: 'a.mp4' }],
      ['storage backslash', { storage: 'a\\\\b', path: 'a.mp4' }],
      ['non-string storage', { storage: 3, path: 'a.mp4' }],
      ['non-string path', { storage: 'clips', path: null }],
      ['a string', 'a.mp4'],
    ])('renders no media for %s', async (_n, clip) => {
      await open(clip)
      expect(document.querySelector('video, audio, img.dw-clip')).toBeNull()
    })
  })
})
