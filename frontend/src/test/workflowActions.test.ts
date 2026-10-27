import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { createWorkflow: vi.fn(), importWorkflow: vi.fn(), workflows: vi.fn(), deleteWorkflow: vi.fn() } }
})

import { ApiError, api } from '../api/client'
import { deleteWorkflow, exportWorkflow, nav, newWorkflow, openWorkflowFile } from '../components/workflowActions'
import { useToasts } from '../store/toasts'
import type { Workflow, WorkflowListItem } from '../types'

const WF = { version: 1, name: 'My Flow', slug: 'my-flow', revision: 3, nodes: [], edges: [] } as unknown as Workflow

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
const toasts = () => useToasts.getState().items.map((t) => t.text)

beforeEach(() => {
  vi.mocked(api.deleteWorkflow).mockReset()
  vi.spyOn(nav, 'go').mockImplementation(() => {})
  useToasts.setState({ items: [] })
})
afterEach(() => vi.restoreAllMocks())

describe('workflow actions', () => {
  it('New asks for a name, creates the workflow and opens it', async () => {
    vi.spyOn(window, 'prompt').mockReturnValue('Fresh one')
    vi.mocked(api.createWorkflow).mockResolvedValue({ ...WF, slug: 'fresh-one' })
    await newWorkflow()
    expect(api.createWorkflow).toHaveBeenCalledWith('Fresh one')
    expect(nav.go).toHaveBeenCalledWith('/?workflow=fresh-one')
  })

  it('New does nothing when the name prompt is cancelled or blank', async () => {
    vi.spyOn(window, 'prompt').mockReturnValueOnce(null).mockReturnValueOnce('   ')
    await newWorkflow()
    await newWorkflow()
    expect(api.createWorkflow).not.toHaveBeenCalled()
  })

  it('New explains a taken name', async () => {
    vi.spyOn(window, 'prompt').mockReturnValue('My Flow')
    vi.mocked(api.createWorkflow).mockRejectedValue(new ApiError(409, 'workflow already exists'))
    await newWorkflow()
    expect(useToasts.getState().items.map((t) => t.text)).toEqual(['A workflow named "My Flow" already exists.'])
    expect(nav.go).not.toHaveBeenCalled()
  })

  it('Open sends the file to import and opens what it was saved as', async () => {
    vi.mocked(api.importWorkflow).mockResolvedValue({ ...WF, slug: 'my-flow-2' })
    await openWorkflowFile(new File([JSON.stringify(WF)], 'whatever.json'))
    expect(api.importWorkflow).toHaveBeenCalledWith(WF)
    expect(nav.go).toHaveBeenCalledWith('/?workflow=my-flow-2')
  })

  it('Open says so when the file is not JSON', async () => {
    await openWorkflowFile(new File(['not json'], 'notes.txt'))
    expect(api.importWorkflow).not.toHaveBeenCalled()
    expect(useToasts.getState().items.map((t) => t.text)).toEqual(['notes.txt is not a workflow file.'])
  })

  it('Open reports a file the server refuses', async () => {
    vi.mocked(api.importWorkflow).mockRejectedValue(new ApiError(422, 'bad'))
    await openWorkflowFile(new File(['{"hello": 1}'], 'x.json'))
    expect(useToasts.getState().items.map((t) => t.text)).toEqual(['x.json is not a workflow file.'])
  })

  it('Export downloads the workflow as <slug>.json', async () => {
    const blobs: Blob[] = []
    vi.stubGlobal('URL', { ...URL, createObjectURL: (b: Blob) => (blobs.push(b), 'blob:x'), revokeObjectURL: vi.fn() })
    let download = ''
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      download = this.download
    })
    exportWorkflow(WF)
    expect(download).toBe('my-flow.json')
    expect(JSON.parse(await blobs[0]!.text())).toEqual(WF)
    vi.unstubAllGlobals()
  })

  it('Delete asks, deletes and opens the most recently edited workflow left', async () => {
    vi.mocked(api.workflows).mockResolvedValue([row('newest'), row('gone'), row('older')])
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
    await deleteWorkflow('gone')
    expect(confirm).toHaveBeenCalledWith('Delete "GONE"? This cannot be undone.')
    expect(api.deleteWorkflow).toHaveBeenCalledWith('gone')
    expect(nav.go).toHaveBeenCalledWith('/?workflow=newest')
  })

  it('Delete of a copy of an example says the example comes back, and reopens it', async () => {
    vi.mocked(api.workflows).mockResolvedValue([row('demo', { has_example: true }), row('other')])
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
    await deleteWorkflow('demo')
    expect(confirm).toHaveBeenCalledWith('Delete your copy of "DEMO"? The example comes back as it shipped.')
    expect(nav.go).toHaveBeenCalledWith('/?workflow=demo')
  })

  it('Delete does nothing when not confirmed', async () => {
    vi.mocked(api.workflows).mockResolvedValue([row('gone')])
    vi.spyOn(window, 'confirm').mockReturnValue(false)
    await deleteWorkflow('gone')
    expect(api.deleteWorkflow).not.toHaveBeenCalled()
    expect(nav.go).not.toHaveBeenCalled()
  })

  it('Delete refuses a shipped example without asking', async () => {
    vi.mocked(api.workflows).mockResolvedValue([row('demo', { source: 'example', has_example: true })])
    const confirm = vi.spyOn(window, 'confirm')
    await deleteWorkflow('demo')
    expect(confirm).not.toHaveBeenCalled()
    expect(api.deleteWorkflow).not.toHaveBeenCalled()
    expect(toasts()).toEqual(['"DEMO" is a shipped example; there is nothing of yours to delete.'])
  })

  it('Delete explains a live workflow', async () => {
    vi.mocked(api.workflows).mockResolvedValue([row('live', { operator: true })])
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    vi.mocked(api.deleteWorkflow).mockRejectedValue(new ApiError(409, 'stop the operator and the run first'))
    await deleteWorkflow('live')
    expect(toasts()).toEqual(['Stop the operator and the run before deleting the workflow.'])
    expect(nav.go).not.toHaveBeenCalled()
  })

  it('Delete of the last workflow goes to the start page', async () => {
    vi.mocked(api.workflows).mockResolvedValue([row('only')])
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    await deleteWorkflow('only')
    expect(nav.go).toHaveBeenCalledWith('/')
  })
})
