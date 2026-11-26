import { act, cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { workflows: vi.fn() } }
})

vi.mock('../components/workflowActions', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../components/workflowActions')>()
  return {
  pickerOrder: actual.pickerOrder,
  isLiveWorkflow: actual.isLiveWorkflow,
  openWorkflow: vi.fn(),
  newWorkflow: vi.fn(),
  openWorkflowFromDisk: vi.fn(),
  exportWorkflow: vi.fn(),
  deleteWorkflow: vi.fn(),
  renameWorkflow: vi.fn(),
  }
})

import { api } from '../api/client'
import { deleteWorkflow, exportWorkflow, newWorkflow, openWorkflowFromDisk, renameWorkflow } from '../components/workflowActions'
import { useWindows } from '../store/windows'
import { useWorkflow } from '../store/workflow'
import WorkflowPicker from '../components/WorkflowPicker'
import type { WorkflowListItem } from '../types'

const row = (slug: string, patch: Partial<WorkflowListItem> = {}): WorkflowListItem => ({
  slug,
  name: slug.toUpperCase(),
  updated_at: '2026-10-27T09:00:00+00:00',
  operator: false,
  run: null,
  source: 'user',
  has_example: false,
  ...patch,
})

// The store's order: most recently edited first.
const LIST = [
  row('fresh'),
  row('current', { operator: true }),
  row('older', { run: 'waiting' }),
  row('oldest', { operator: true, run: 'running' }),
]

beforeEach(() => {
  vi.mocked(api.workflows).mockReset().mockResolvedValue(LIST)
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

describe('WorkflowPicker', () => {
  it('shows the current name and how many other workflows are live', async () => {
    render(<WorkflowPicker slug="current" name="Current" onPick={() => {}} />)
    const button = screen.getByRole('button', { name: /Current/ })
    expect(await within(button).findByText('2 live')).toBeTruthy()
  })

  it('shows no live count when only the current workflow is live', async () => {
    vi.mocked(api.workflows).mockResolvedValue([row('current', { operator: true }), row('fresh')])
    render(<WorkflowPicker slug="current" name="Current" onPick={() => {}} />)
    await act(async () => {})
    expect(screen.queryByText(/live$/)).toBeNull()
  })

  it('lists every workflow, live ones first, each keeping the edit order', async () => {
    render(<WorkflowPicker slug="current" name="Current" onPick={() => {}} />)
    await userEvent.click(screen.getByRole('button', { name: /Current/ }))
    const items = await screen.findAllByRole('menuitem')
    expect(items.filter((i) => i.dataset.slug).map((i) => i.dataset.slug)).toEqual(['current', 'older', 'oldest', 'fresh'])
  })

  it('marks the operator, the run status and the current workflow', async () => {
    render(<WorkflowPicker slug="current" name="Current" onPick={() => {}} />)
    await userEvent.click(screen.getByRole('button', { name: /Current/ }))
    const [current, older, oldest, fresh] = (await screen.findAllByRole('menuitem')).filter((i) => i.dataset.slug)
    expect(current!.getAttribute('aria-current')).toBe('true')
    expect(within(current!).getByTitle('Operator running')).toBeTruthy()
    expect(within(older!).getByText('waiting')).toBeTruthy()
    expect(within(older!).queryByTitle('Operator running')).toBeNull()
    expect(within(oldest!).getByText('running')).toBeTruthy()
    expect(within(oldest!).getByTitle('Operator running')).toBeTruthy()
    expect(within(fresh!).getByText('FRESH')).toBeTruthy()
    expect(fresh!.getAttribute('aria-current')).toBeNull()
  })

  it('picking another workflow opens it; picking the current one only closes the menu', async () => {
    const onPick = vi.fn()
    render(<WorkflowPicker slug="current" name="Current" onPick={onPick} />)
    await userEvent.click(screen.getByRole('button', { name: /Current/ }))
    await userEvent.click(await screen.findByRole('menuitem', { name: /OLDER/ }))
    expect(onPick).toHaveBeenCalledWith('older')
    await userEvent.click(screen.getByRole('button', { name: /Current/ }))
    await userEvent.click(await screen.findByRole('menuitem', { name: /CURRENT/ }))
    expect(onPick).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('refreshes every 5 s while open and every 15 s while closed', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    render(<WorkflowPicker slug="current" name="Current" onPick={() => {}} />)
    await act(async () => {})
    expect(api.workflows).toHaveBeenCalledTimes(1)
    await act(async () => vi.advanceTimersByTime(15_000))
    expect(api.workflows).toHaveBeenCalledTimes(2)
    await userEvent.click(screen.getByRole('button', { name: /Current/ }))
    expect(api.workflows).toHaveBeenCalledTimes(3) // opening reloads right away
    await act(async () => vi.advanceTimersByTime(5_000))
    expect(api.workflows).toHaveBeenCalledTimes(4)
  })

  it('says so when the list fails to load', async () => {
    vi.mocked(api.workflows).mockRejectedValue(new Error('boom'))
    render(<WorkflowPicker slug="current" name="Current" onPick={() => {}} />)
    await userEvent.click(screen.getByRole('button', { name: /Current/ }))
    expect(await screen.findByText('Failed to load workflows')).toBeTruthy()
  })

  it('offers Rename… right after Delete…, for the workflow on screen', async () => {
    useWorkflow.setState({ workflow: { slug: 'current', name: 'Current' } as never })
    render(<WorkflowPicker slug="current" name="Current" onPick={() => {}} />)
    await userEvent.click(screen.getByRole('button', { name: /Current/ }))
    await screen.findByRole('menuitem', { name: 'Delete…' })
    const labels = screen.getAllByRole('menuitem').map((b) => b.textContent)
    expect(labels[labels.indexOf('Delete…') + 1]).toBe('Rename…')
    await userEvent.click(screen.getByRole('menuitem', { name: 'Rename…' }))
    expect(renameWorkflow).toHaveBeenCalledWith('current')
  })

  it('offers Storage… right after Rename…, which opens the leftover storage', async () => {
    useWindows.setState({ leftoverOpen: false })
    render(<WorkflowPicker slug="current" name="Current" onPick={() => {}} />)
    await userEvent.click(screen.getByRole('button', { name: /Current/ }))
    await screen.findByRole('menuitem', { name: 'Rename…' })
    const labels = screen.getAllByRole('menuitem').map((b) => b.textContent)
    expect(labels[labels.indexOf('Rename…') + 1]).toBe('Storage…')
    await userEvent.click(screen.getByRole('menuitem', { name: 'Storage…' }))
    expect(useWindows.getState().leftoverOpen).toBe(true)
  })

  it('offers New, Open, Export and Delete of the workflow on screen', async () => {
    const wf = { slug: 'current', name: 'Current' } as never
    useWorkflow.setState({ workflow: wf })
    render(<WorkflowPicker slug="current" name="Current" onPick={() => {}} />)
    const open = () => userEvent.click(screen.getByRole('button', { name: /Current/ }))
    await open()
    await userEvent.click(await screen.findByRole('menuitem', { name: 'New…' }))
    await open()
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Open…' }))
    await open()
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Export' }))
    await open()
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Delete…' }))
    expect(deleteWorkflow).toHaveBeenCalledWith('current')
    expect(newWorkflow).toHaveBeenCalled()
    expect(openWorkflowFromDisk).toHaveBeenCalled()
    expect(exportWorkflow).toHaveBeenCalledWith(wf)
    expect(screen.queryByRole('menu')).toBeNull()
  })
})
