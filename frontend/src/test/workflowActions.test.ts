import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { createWorkflow: vi.fn(), importWorkflow: vi.fn() } }
})

import { ApiError, api } from '../api/client'
import { exportWorkflow, nav, newWorkflow, openWorkflowFile } from '../components/workflowActions'
import { useToasts } from '../store/toasts'
import type { Workflow } from '../types'

const WF = { version: 1, name: 'My Flow', slug: 'my-flow', revision: 3, nodes: [], edges: [] } as unknown as Workflow

beforeEach(() => {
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
})
