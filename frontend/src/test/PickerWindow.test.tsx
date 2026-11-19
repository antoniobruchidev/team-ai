import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { nodeLastRun: vi.fn().mockResolvedValue(null), blob: vi.fn(), provideInput: vi.fn() } }
})

import { api } from '../api/client'
import DisplayWindows from '../components/DisplayWindow'
import { initialRunData, useRun } from '../store/run'
import { useWindows } from '../store/windows'
import { useWorkflow } from '../store/workflow'

const schema = {
  type: 'string',
  enum: ['0', '1'],
  'x-choices': [
    { id: '0', label: 'ComfyUI', details: 'image a, port 8188' },
    { id: '1', label: 'ComfyUI', details: { image: 'b', port: 9000 } },
  ],
}

beforeEach(() => {
  vi.mocked(api.provideInput).mockReset().mockResolvedValue(undefined as never)
  useRun.setState(initialRunData())
  useWindows.setState({ displays: [], ticketsOpen: false })
  useWorkflow.setState({
    workflow: { slug: 'w', nodes: [{ id: 'p', type: 'picker', title: 'Template', position: { x: 0, y: 0 }, config: {} }] } as never,
  })
  act(() => useWindows.getState().openDisplay('p'))
})
afterEach(cleanup)

describe('Picker window', () => {
  it('shows duplicate labels with details and answers with the clicked choice id', async () => {
    useRun.setState({
      run: { id: 'r1' } as never,
      pendingInputs: [{ nodeId: 'p', iteration: 1, prompt: 'Pick a template', schema }],
    })
    render(<DisplayWindows />)
    const buttons = await screen.findAllByRole('button', { name: /ComfyUI/ })
    expect(buttons).toHaveLength(2)
    expect(screen.getByText('image a, port 8188')).toBeInTheDocument()
    expect(screen.getByText('{"image":"b","port":9000}')).toBeInTheDocument()
    fireEvent.click(buttons[1])
    await vi.waitFor(() => expect(api.provideInput).toHaveBeenCalledWith('r1', 'p', '1'))
  })

  it('says so when nothing is waiting, and shows why a run found nothing to choose', async () => {
    useRun.setState({ run: { id: 'r1' } as never, nodes: { p: { status: 'failed', iteration: 1, chunks: '', error: 'nothing to choose from: the choices list is empty' } } as never })
    render(<DisplayWindows />)
    expect(await screen.findByText(/nothing to choose from: the choices list is empty/)).toBeInTheDocument()
  })
})
