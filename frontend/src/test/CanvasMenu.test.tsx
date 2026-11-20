import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../components/workflowActions', () => ({
  newWorkflow: vi.fn(),
  openWorkflowFromDisk: vi.fn(),
  exportWorkflow: vi.fn(),
  deleteWorkflow: vi.fn(),
  renameWorkflow: vi.fn(),
}))

import CanvasMenu from '../components/CanvasMenu'
import { deleteWorkflow, exportWorkflow, newWorkflow, openWorkflowFromDisk, renameWorkflow } from '../components/workflowActions'
import { useWindows } from '../store/windows'
import { useWorkflow } from '../store/workflow'
import type { NodeTypeInfo, Workflow } from '../types'

const WF = {
  version: 1,
  name: 'Flow',
  slug: 'flow',
  revision: 1,
  nodes: [
    { id: 'goal', type: 'goal', title: 'Goal', position: { x: 0, y: 0 }, config: {} },
    { id: 'operator', type: 'operator', title: 'Operator', position: { x: 0, y: 0 }, config: {} },
    { id: 'txt', type: 'text', title: '', position: { x: 0, y: 0 }, config: {} },
    { id: 'txt2', type: 'text', title: '', position: { x: 0, y: 0 }, config: {} },
    { id: 'b1', type: 'group', title: 'Box', position: { x: 0, y: 0 }, config: {} },
    { id: 'm1', type: 'lib:render@1', title: '', position: { x: 0, y: 0 }, config: {} },
  ],
  edges: [],
} as unknown as Workflow

const duplicateNode = vi.fn()
const removeNode = vi.fn()
const group = vi.fn(async () => {})
const ungroup = vi.fn(async () => {})
const MASTER = {
  name: 'lib:render@1', family: 'library', title: 'Render', description: '', inputs: [], outputs: [],
  config_schema: {}, ui: {},
  library: { name: 'render', version: 1, effect: 'read', secrets: [], packages: [], master: true, inside: 2 },
} as unknown as NodeTypeInfo

beforeEach(() => {
  vi.clearAllMocks()
  useWorkflow.setState({ workflow: WF, registry: [MASTER], duplicateNode, removeNode, group, ungroup })
})
afterEach(cleanup)

// By the start of the label: Remove carries its key hint.
const item = (name: string) =>
  screen.getByRole('menuitem', { name: (n) => n === name || n.startsWith(`${name} `) }) as HTMLButtonElement

describe('CanvasMenu', () => {
  it('on empty canvas offers the workflow commands and greys out the block ones', () => {
    render(<CanvasMenu x={10} y={10} nodeId={null} onClose={() => {}} />)
    expect(item('New…').disabled).toBe(false)
    expect(item('Open…').disabled).toBe(false)
    expect(item('Export').disabled).toBe(false)
    expect(item('Duplicate').disabled).toBe(true)
    expect(item('Remove').disabled).toBe(true)
  })

  it('on a block duplicates and removes that block, then closes', async () => {
    const onClose = vi.fn()
    render(<CanvasMenu x={10} y={10} nodeId="txt" onClose={onClose} />)
    await userEvent.click(item('Duplicate'))
    expect(duplicateNode).toHaveBeenCalledWith('txt')
    await userEvent.click(item('Remove'))
    expect(removeNode).toHaveBeenCalledWith('txt')
    expect(onClose).toHaveBeenCalledTimes(2)
  })

  it('offers Rename… right after Delete…, for the workflow on screen', async () => {
    render(<CanvasMenu x={10} y={10} nodeId={null} onClose={() => {}} />)
    const labels = screen.getAllByRole('menuitem').map((b) => b.textContent)
    expect(labels[labels.indexOf('Delete…') + 1]).toBe('Rename…')
    await userEvent.click(item('Rename…'))
    expect(renameWorkflow).toHaveBeenCalledWith('flow')
  })

  it('greys out the block commands on Goal and Operator', () => {
    render(<CanvasMenu x={10} y={10} nodeId="operator" onClose={() => {}} />)
    expect(item('Duplicate').disabled).toBe(true)
    expect(item('Remove').disabled).toBe(true)
  })

  it('runs the workflow commands; Export and Delete act on the workflow on screen', async () => {
    render(<CanvasMenu x={10} y={10} nodeId={null} onClose={() => {}} />)
    await userEvent.click(item('New…'))
    await userEvent.click(item('Open…'))
    await userEvent.click(item('Export'))
    await userEvent.click(item('Delete…'))
    expect(deleteWorkflow).toHaveBeenCalledWith('flow')
    expect(newWorkflow).toHaveBeenCalled()
    expect(openWorkflowFromDisk).toHaveBeenCalled()
    expect(exportWorkflow).toHaveBeenCalledWith(WF)
  })

  it('closes on Escape and on a click outside', () => {
    const onClose = vi.fn()
    render(<CanvasMenu x={10} y={10} nodeId={null} onClose={onClose} />)
    fireEvent.keyDown(document, { key: 'Escape' })
    fireEvent.mouseDown(document.body)
    expect(onClose).toHaveBeenCalledTimes(2)
  })
})

describe('CanvasMenu boxes', () => {
  it('says Remove from canvas, never deleting', () => {
    render(<CanvasMenu x={0} y={0} nodeId="txt" onClose={() => {}} />)
    expect(item('Remove from canvas').textContent).toBe('Remove from canvas')
  })

  it('offers Group only when two or more nodes are selected, and groups them', async () => {
    const onClose = vi.fn()
    const { unmount } = render(<CanvasMenu x={0} y={0} nodeId="txt" selection={['txt']} onClose={() => {}} />)
    expect(screen.queryByRole('menuitem', { name: 'Group' })).toBeNull()
    unmount()
    render(<CanvasMenu x={0} y={0} nodeId="txt" selection={['txt', 'txt2']} onClose={onClose} />)
    await userEvent.click(screen.getByRole('menuitem', { name: 'Group' }))
    expect(group).toHaveBeenCalledWith(['txt', 'txt2'])
    expect(onClose).toHaveBeenCalled()
  })

  it('offers Ungroup on a group and on a master node, not on a plain node', async () => {
    const { unmount } = render(<CanvasMenu x={0} y={0} nodeId="txt" onClose={() => {}} />)
    expect(screen.queryByRole('menuitem', { name: 'Ungroup' })).toBeNull()
    unmount()
    const again = render(<CanvasMenu x={0} y={0} nodeId="b1" onClose={() => {}} />)
    await userEvent.click(screen.getByRole('menuitem', { name: 'Ungroup' }))
    expect(ungroup).toHaveBeenCalledWith('b1')
    again.unmount()
    render(<CanvasMenu x={0} y={0} nodeId="m1" onClose={() => {}} />)
    await userEvent.click(screen.getByRole('menuitem', { name: 'Ungroup' }))
    expect(ungroup).toHaveBeenCalledWith('m1')
  })
})

describe('CanvasMenu Storage…', () => {
  it('sits right after Rename… and opens the leftover storage', async () => {
    useWindows.setState({ leftoverOpen: false })
    render(<CanvasMenu x={0} y={0} nodeId={null} onClose={() => {}} />)
    const labels = screen.getAllByRole('menuitem').map((b) => b.textContent)
    expect(labels[labels.indexOf('Rename…') + 1]).toBe('Storage…')
    await userEvent.click(screen.getByRole('menuitem', { name: 'Storage…' }))
    expect(useWindows.getState().leftoverOpen).toBe(true)
  })
})
