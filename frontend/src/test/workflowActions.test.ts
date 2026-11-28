import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { createWorkflow: vi.fn(), importWorkflow: vi.fn(), workflows: vi.fn(), deleteWorkflow: vi.fn(), renameWorkflow: vi.fn(), workflowVolumes: vi.fn() } }
})

import { ApiError, api } from '../api/client'
import { deleteWorkflow, exportWorkflow, nav, newWorkflow, openRun, openWorkflowFile, renameWorkflow } from '../components/workflowActions'
import { useRun } from '../store/run'
import { useToasts } from '../store/toasts'
import { useWorkflow } from '../store/workflow'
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
  vi.mocked(api.renameWorkflow).mockReset()
  vi.mocked(api.workflowVolumes).mockReset().mockResolvedValue([])
  vi.spyOn(nav, 'go').mockImplementation(() => {})
  useToasts.setState({ items: [] })
})
afterEach(() => vi.restoreAllMocks())

describe('workflow actions', () => {
  it('opens a run of the workflow on screen in place', async () => {
    useWorkflow.setState({ workflow: WF })
    const attach = vi.spyOn(useRun.getState(), 'attach').mockResolvedValue()
    await openRun('my-flow', 'run1')
    expect(attach).toHaveBeenCalledWith('run1')
    expect(nav.go).not.toHaveBeenCalled()
  })

  it('opens a run of another workflow by loading that workflow with the run', async () => {
    useWorkflow.setState({ workflow: WF })
    const attach = vi.spyOn(useRun.getState(), 'attach').mockResolvedValue()
    await openRun('other flow', 'run 2')
    expect(nav.go).toHaveBeenCalledWith('/?workflow=other%20flow&run=run%202')
    expect(attach).not.toHaveBeenCalled()
  })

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

  it('Delete lists the volumes that go with the workflow', async () => {
    vi.mocked(api.workflows).mockResolvedValue([row('gone'), row('other')])
    vi.mocked(api.workflowVolumes).mockResolvedValue([
      { node_id: 'a', title: 'Qdrant data', bytes: 5 * 1024 * 1024 },
      { node_id: 'b', title: 'Cache', bytes: null },
    ])
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
    await deleteWorkflow('gone')
    const q = confirm.mock.calls[0][0]
    expect(q).toContain('Delete "GONE"?')
    expect(q).toContain('Qdrant data (5 MB)')
    expect(q).toContain('Cache (size unknown)')
    expect(q).toContain('goes too')
    expect(api.deleteWorkflow).toHaveBeenCalledWith('gone')
  })

  it('Delete toasts the server message when a volume cannot be removed', async () => {
    vi.mocked(api.workflows).mockResolvedValue([row('gone')])
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    vi.mocked(api.deleteWorkflow).mockRejectedValue(new ApiError(502, 'could not delete the data of Storage a: busy'))
    await deleteWorkflow('gone')
    expect(toasts()).toEqual(['could not delete the data of Storage a: busy'])
  })

  it('Delete warns, rather than staying silent, when the container data cannot be listed', async () => {
    vi.mocked(api.workflows).mockResolvedValue([row('gone'), row('other')])
    vi.mocked(api.workflowVolumes).mockRejectedValue(new ApiError(500, 'boom'))
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    await deleteWorkflow('gone')
    expect(confirm.mock.calls[0][0]).toContain('Its container data could not be listed and will be deleted too. Delete anyway?')
    expect(api.deleteWorkflow).not.toHaveBeenCalled()
  })

  it('Delete toasts why a volume in use refused it', async () => {
    vi.mocked(api.workflows).mockResolvedValue([row('gone')])
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    const why = 'Storage b (volume v) is still used by container old-web; nothing was deleted'
    vi.mocked(api.deleteWorkflow).mockRejectedValue(new ApiError(409, why))
    await deleteWorkflow('gone')
    expect(toasts()).toEqual([why])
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

  it('Rename asks with the current name and opens the new slug', async () => {
    vi.mocked(api.workflows).mockResolvedValue([row('combo')])
    const prompt = vi.spyOn(window, 'prompt').mockReturnValue('Condo')
    vi.mocked(api.renameWorkflow).mockResolvedValue({ workflow: { ...WF, slug: 'condo' }, warnings: [] })
    await renameWorkflow('combo')
    expect(prompt).toHaveBeenCalledWith('New name of the workflow', 'COMBO')
    expect(api.renameWorkflow).toHaveBeenCalledWith('combo', 'Condo')
    expect(nav.go).toHaveBeenCalledWith('/?workflow=condo')
  })

  it('Rename moves the heard list', async () => {
    localStorage.setItem('harness.heard.combo', '["1:1"]')
    vi.mocked(api.workflows).mockResolvedValue([row('combo')])
    vi.spyOn(window, 'prompt').mockReturnValue('Condo')
    vi.mocked(api.renameWorkflow).mockResolvedValue({ workflow: { ...WF, slug: 'condo' }, warnings: [] })
    await renameWorkflow('combo')
    expect(localStorage.getItem('harness.heard.condo')).toBe('["1:1"]')
    expect(localStorage.getItem('harness.heard.combo')).toBeNull()
    localStorage.removeItem('harness.heard.condo')
  })

  it('Rename does nothing on cancel, blank or the same name', async () => {
    vi.mocked(api.workflows).mockResolvedValue([row('combo')])
    vi.spyOn(window, 'prompt').mockReturnValueOnce(null).mockReturnValueOnce('  ').mockReturnValueOnce(' COMBO ')
    await renameWorkflow('combo')
    await renameWorkflow('combo')
    await renameWorkflow('combo')
    expect(api.renameWorkflow).not.toHaveBeenCalled()
    expect(nav.go).not.toHaveBeenCalled()
  })

  it('Rename refuses an example', async () => {
    vi.mocked(api.workflows).mockResolvedValue([row('ex', { source: 'example' })])
    const prompt = vi.spyOn(window, 'prompt')
    await renameWorkflow('ex')
    expect(prompt).not.toHaveBeenCalled()
    expect(api.renameWorkflow).not.toHaveBeenCalled()
    expect(toasts()).toEqual(['"EX" is a shipped example and cannot be renamed.'])
  })

  it('Rename shows warnings before opening', async () => {
    vi.mocked(api.workflows).mockResolvedValue([row('combo')])
    vi.spyOn(window, 'prompt').mockReturnValue('Condo')
    const order: string[] = []
    vi.spyOn(window, 'alert').mockImplementation((t) => void order.push(`alert:${t}`))
    vi.mocked(nav.go).mockImplementation((u) => void order.push(`go:${u}`))
    vi.mocked(api.renameWorkflow).mockResolvedValue({ workflow: { ...WF, slug: 'condo' }, warnings: ['tickets still name combo'] })
    await renameWorkflow('combo')
    expect(order).toEqual(['alert:tickets still name combo', 'go:/?workflow=condo'])
  })

  it('Rename toasts a live workflow and a taken name', async () => {
    vi.mocked(api.workflows).mockResolvedValue([row('combo')])
    vi.spyOn(window, 'prompt').mockReturnValue('Condo')
    vi.mocked(api.renameWorkflow)
      .mockRejectedValueOnce(new ApiError(409, 'stop the operator and the run first'))
      .mockRejectedValueOnce(new ApiError(409, 'workflow already exists'))
    await renameWorkflow('combo')
    await renameWorkflow('combo')
    expect(toasts()).toEqual([
      'Stop the operator and the run before renaming the workflow.',
      'A workflow named "Condo" already exists.',
    ])
  })

  it('Rename saves unsaved edits first', async () => {
    vi.mocked(api.workflows).mockResolvedValue([row('combo')])
    vi.spyOn(window, 'prompt').mockReturnValue('Condo')
    const order: string[] = []
    const save = vi.fn(async () => {
      order.push('save')
      useWorkflow.setState({ workflow: null, dirty: false })
    })
    useWorkflow.setState({ workflow: { ...WF, slug: 'combo' }, dirty: true, save })
    vi.mocked(api.renameWorkflow).mockImplementation(async () => {
      order.push('rename')
      return { workflow: { ...WF, slug: 'condo' }, warnings: [] }
    })
    await renameWorkflow('combo')
    expect(order).toEqual(['save', 'rename'])
    useWorkflow.setState({ workflow: null, dirty: false })
  })

  it('Rename stops when the unsaved edits cannot be saved', async () => {
    vi.mocked(api.workflows).mockResolvedValue([row('combo')])
    vi.spyOn(window, 'prompt').mockReturnValue('Condo')
    useWorkflow.setState({ workflow: { ...WF, slug: 'combo' }, dirty: true, save: vi.fn(async () => {}) })
    await renameWorkflow('combo')
    expect(api.renameWorkflow).not.toHaveBeenCalled()
    expect(toasts()).toEqual(['Could not save the workflow before renaming it.'])
    useWorkflow.setState({ workflow: null, dirty: false })
  })

  it('Rename shows why a name with leftover history is refused', async () => {
    vi.mocked(api.workflows).mockResolvedValue([row('combo')])
    vi.spyOn(window, 'prompt').mockReturnValue('Condo')
    vi.mocked(api.renameWorkflow).mockRejectedValue(
      new ApiError(409, 'a deleted workflow with that name left its history; pick another name'),
    )
    await renameWorkflow('combo')
    expect(toasts()).toEqual(['A deleted workflow named "Condo" left its history; pick another name.'])
  })
})

