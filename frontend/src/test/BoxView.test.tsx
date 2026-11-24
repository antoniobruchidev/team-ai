import { ReactFlowProvider, useReactFlow } from '@xyflow/react'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: {
      box: vi.fn(), ports: vi.fn(), workflow: vi.fn(), saveWorkflow: vi.fn(), nodes: vi.fn(),
      libraryVersion: vi.fn(), nodeLastRun: vi.fn(), nodeHistory: vi.fn(), workflowWaiting: vi.fn(),
    },
  }
})
vi.mock('../api/ws', () => ({
  connectWorkflow: vi.fn(() => ({ close: vi.fn() })),
  connectHanded: vi.fn(() => ({ close: vi.fn() })),
}))
vi.mock('../components/settings/SettingsWindow', () => ({ SettingsWindow: () => null }))
vi.mock('../components/Proposals', () => ({ default: () => null }))
vi.mock('../components/Tickets', () => ({ default: () => null }))
vi.mock('../components/SandboxNotice', () => ({ default: () => null }))
vi.mock('../components/WorkflowPicker', () => ({ default: ({ name }: { name: string }) => <span>{name}</span> }))
vi.mock('../components/workflowActions', () => ({
  newWorkflow: vi.fn(), openWorkflowFromDisk: vi.fn(), exportWorkflow: vi.fn(), deleteWorkflow: vi.fn(),
  renameWorkflow: vi.fn(),
}))

import { api, type BoxData } from '../api/client'
import Canvas from '../components/Canvas'
import Inspector from '../components/Inspector'
import TopBar from '../components/TopBar'
import { clearMasterGraphs } from '../components/nodes/NodeNotices'
import { initialRunData, useRun } from '../store/run'
import { useWindows } from '../store/windows'
import { useWorkflow } from '../store/workflow'
import type { NodeTypeInfo, PortInfo, WfNode, Workflow } from '../types'

beforeAll(() => {
  class RO {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  globalThis.ResizeObserver ??= RO as unknown as typeof ResizeObserver
  globalThis.DOMMatrixReadOnly ??= class {
    m22 = 1
    constructor() {}
  } as unknown as typeof DOMMatrixReadOnly
})

const port = (name: string, type: string, required = true): PortInfo => ({ name, type, required, many: false })
const lib = (name: string, extra: Partial<NodeTypeInfo> = {}, master = false): NodeTypeInfo => ({
  name: `lib:${name}@1`, family: 'library', title: name, description: '',
  inputs: [port('text', 'text')], outputs: [port('text', 'text')], config_schema: {}, ui: {},
  library: { name, version: 1, effect: 'read', secrets: [], packages: [], master, inside: master ? 3 : undefined,
    registry_name: master ? 'comfyui_render[local][v1]' : undefined },
  ...extra,
})
const RENDER = lib('comfyui_render', {
  inputs: [port('prompt', 'text'), port('reference', 'image', false)], outputs: [port('image', 'image')],
}, true)
const GROUP: NodeTypeInfo = {
  name: 'group', family: 'box', title: 'Group', description: '', inputs: [], outputs: [], config_schema: {}, ui: {},
}
const TEXT: NodeTypeInfo = {
  name: 'text', family: 'x', title: 'Text', description: '', inputs: [], outputs: [port('text', 'text')],
  config_schema: { properties: { text: { type: 'string' } } }, ui: {},
}
const REGISTRY = [RENDER, GROUP, TEXT, lib('send_ref'), lib('render_job')]

const node = (id: string, type: string, title = '', config: Record<string, unknown> = {}, x = 0): WfNode =>
  ({ id, type, title, position: { x, y: 0 }, config })

const FETCH_GRAPH = { nodes: [node('fetch', 'text', 'fetch the file', { text: 'go' })], edges: [], inputs: [], outputs: [] }
const OUTER: BoxData = {
  node: 'b1', type: 'lib:comfyui_render@1', title: 'Render', published: true,
  registry_name: 'comfyui_render[local][v1]', optional: ['reference'],
  graph: {
    nodes: [
      node('send', 'lib:send_ref@1', 'send reference', {}, 0),
      node('render', 'lib:render_job@1', 'render', {}, 300),
      node('g2', 'group', 'Fetch', FETCH_GRAPH as unknown as Record<string, unknown>, 600),
    ],
    edges: [{ id: 'send:text->render:text', source: 'send', source_port: 'text', target: 'render', target_port: 'text', kind: 'data', back: false }],
    inputs: [
      { name: 'prompt', type: 'text', targets: [['render', 'text']] },
      { name: 'reference', type: 'image', targets: [['send', 'text']] },
    ],
    outputs: [{ name: 'image', type: 'image', node: 'render', port: 'text' }],
  },
}
const NESTED: BoxData = {
  node: 'b1.g2', type: 'group', title: 'Fetch', published: false, registry_name: null, optional: [], graph: FETCH_GRAPH,
}

const workflow = (): Workflow => ({
  version: 1, name: 'marketing-video', slug: 'mv', revision: 3,
  nodes: [node('txt', 'text', 'Outer text', { text: 'hi' }), node('b1', 'lib:comfyui_render@1', 'Render', {}, 300)],
  edges: [{ id: 'txt:text->b1:prompt', source: 'txt', source_port: 'text', target: 'b1', target_port: 'prompt', kind: 'data', back: false }],
  settings: { concurrency: 4, max_iterations_per_node: 20 },
})

beforeEach(() => {
  vi.clearAllMocks()
  clearMasterGraphs()
  vi.mocked(api.box).mockImplementation(async (_slug, path) => {
    if (path === 'b1') return OUTER
    if (path === 'b1.g2') return NESTED
    throw new Error('node not found')
  })
  vi.mocked(api.ports).mockImplementation(async (type) => {
    const t = REGISTRY.find((r) => r.name === type)
    return { inputs: t?.inputs ?? [], outputs: t?.outputs ?? [] }
  })
  vi.mocked(api.libraryVersion).mockResolvedValue({ spec: { graph: OUTER.graph } as never, version: 1 } as never)
  vi.mocked(api.nodeLastRun).mockResolvedValue(null)
  vi.mocked(api.nodeHistory).mockResolvedValue([])
  vi.mocked(api.workflowWaiting).mockResolvedValue({ nodes: [] })
  useWorkflow.setState({ ...useWorkflow.getInitialState(), registry: REGISTRY, workflow: workflow(), revision: 3 })
  useRun.setState({ ...initialRunData() })
})
afterEach(cleanup)

const canvas = () =>
  render(
    <ReactFlowProvider>
      <Canvas />
    </ReactFlowProvider>,
  )

const flowNode = (id: string) => document.querySelector(`.react-flow__node[data-id="${id}"]`) as HTMLElement

describe('opening a box', () => {
  it('openBox reads the box and closeBox goes back, one step per nested box', async () => {
    await act(() => useWorkflow.getState().openBox('b1'))
    expect(api.box).toHaveBeenCalledWith('mv', 'b1')
    expect(useWorkflow.getState().openPath).toEqual(['b1'])
    await act(() => useWorkflow.getState().openBox('g2'))
    expect(api.box).toHaveBeenLastCalledWith('mv', 'b1.g2')
    expect(useWorkflow.getState().openPath).toEqual(['b1', 'g2'])
    act(() => useWorkflow.getState().closeBox(1))
    expect(useWorkflow.getState().openPath).toEqual(['b1'])
    act(() => useWorkflow.getState().closeBox(0))
    expect(useWorkflow.getState().openPath).toEqual([])
  })

  it('a box that cannot be read does not stay open', async () => {
    await act(() => useWorkflow.getState().openBox('txt'))
    expect(useWorkflow.getState().openPath).toEqual([])
  })

  it('opening another workflow closes the box', async () => {
    await act(() => useWorkflow.getState().openBox('b1'))
    vi.mocked(api.workflow).mockResolvedValue({ workflow: { ...workflow(), slug: 'other' }, issues: [] } as never)
    await act(() => useWorkflow.getState().open('other'))
    expect(useWorkflow.getState().openPath).toEqual([])
  })

  it('double-clicking a box on the canvas opens it; the whole canvas shows its inside and its ports', async () => {
    canvas()
    expect(screen.getByText('Outer text')).toBeInTheDocument()
    fireEvent.doubleClick(flowNode('b1'))
    await screen.findByText('send reference')
    expect(useWorkflow.getState().openPath).toEqual(['b1'])
    expect(screen.queryByText('Outer text')).toBeNull()
    expect(screen.getByText('render')).toBeInTheDocument()
    expect(screen.getByText('lib:send_ref@1')).toBeInTheDocument() // the inner node's version
    expect(screen.getByText('▸ prompt')).toBeInTheDocument()
    expect(screen.getByText('▸ reference?')).toBeInTheDocument()
    expect(screen.getByText('image ▸')).toBeInTheDocument()
    expect(document.querySelectorAll('.box-port')).toHaveLength(3)
  })

  it('a tap opens a box; a mouse click only selects it', async () => {
    canvas()
    fireEvent.click(flowNode('b1'))
    expect(api.box).not.toHaveBeenCalled()
    const tap = new MouseEvent('click', { bubbles: true })
    Object.defineProperty(tap, 'pointerType', { value: 'touch' })
    fireEvent(flowNode('b1'), tap)
    await screen.findByText('send reference')
  })

  it('inner nodes show their run state from path ids', async () => {
    useRun.setState({ nodes: { 'b1.render': { status: 'running', iteration: 1, chunks: '' } } })
    await act(() => useWorkflow.getState().openBox('b1'))
    canvas()
    await screen.findByText('send reference')
    expect(flowNode('b1.render').querySelector('.hnode')!.className).toContain('node-running')
    expect(flowNode('b1.send').querySelector('.hnode')!.className).not.toContain('node-running')
  })

  it('a click on a Display inside opens its window under its path id', async () => {
    const review = node('rev', 'display', 'Review')
    const graph = { ...OUTER.graph, nodes: [...OUTER.graph.nodes, review] }
    vi.mocked(api.box).mockResolvedValueOnce({ ...OUTER, graph })
    useWindows.setState({ displays: [] })
    await act(() => useWorkflow.getState().openBox('b1'))
    canvas()
    await screen.findByText('Review')
    fireEvent.click(flowNode('b1.rev'))
    expect(useWindows.getState().displays).toEqual(['b1.rev'])
  })

  it('a nested box opens by double-click inside', async () => {
    await act(() => useWorkflow.getState().openBox('b1'))
    canvas()
    await screen.findByText('send reference')
    fireEvent.doubleClick(flowNode('b1.g2'))
    await screen.findByText('fetch the file')
    expect(useWorkflow.getState().openPath).toEqual(['b1', 'g2'])
  })

  it('closing returns to the canvas with its viewport unchanged', async () => {
    let flow: ReturnType<typeof useReactFlow> | null = null
    function Probe() {
      flow = useReactFlow()
      return null
    }
    render(
      <ReactFlowProvider>
        <Canvas />
        <Probe />
      </ReactFlowProvider>,
    )
    await act(async () => {
      await flow!.setViewport({ x: 123, y: -45, zoom: 0.75 })
    })
    const before = (document.querySelector('.react-flow__viewport') as HTMLElement).style.transform
    expect(before).toContain('123')
    fireEvent.doubleClick(flowNode('b1'))
    await screen.findByText('send reference')
    act(() => useWorkflow.getState().closeBox(0))
    await screen.findByText('Outer text')
    expect((document.querySelector('.react-flow__viewport') as HTMLElement).style.transform).toBe(before)
  })
})

describe('inside a box is read-only', () => {
  beforeEach(async () => {
    await act(() => useWorkflow.getState().openBox('b1'))
  })

  it('every edit of the store is inert and nothing is saved', () => {
    const before = useWorkflow.getState().workflow
    const s = useWorkflow.getState()
    expect(() => s.addNode('text', { x: 0, y: 0 })).toThrow()
    s.removeNode('txt')
    s.moveNode('txt', { x: 9, y: 9 })
    s.updateConfig('txt', { text: 'x' })
    s.setTitle('txt', 'x')
    s.setNotes('txt', 'x')
    s.retypeNode('txt', 'lib:send_ref@1')
    expect(s.duplicateNode('txt')).toBeNull()
    expect(s.connect({ source: 'txt', source_port: 'text', target: 'b1', target_port: 'prompt' })).toBe(false)
    s.removeEdge('txt:text->b1:prompt')
    s.toggleBack('txt:text->b1:prompt')
    void s.group(['txt', 'b1'])
    void s.ungroup('b1')
    expect(useWorkflow.getState().workflow).toBe(before)
    expect(useWorkflow.getState().dirty).toBe(false)
    expect(api.saveWorkflow).not.toHaveBeenCalled()
  })

  it('nodes cannot be dragged, connected or removed with Del', async () => {
    canvas()
    await screen.findByText('send reference')
    expect(document.querySelectorAll('.react-flow__node.draggable')).toHaveLength(0)
    expect(document.querySelectorAll('.react-flow__handle.connectable')).toHaveLength(0)
    fireEvent.click(flowNode('b1.send'))
    expect(useWorkflow.getState().selectedId).toBe('b1.send')
    fireEvent.keyDown(document.body, { key: 'Delete' })
    fireEvent.keyDown(document.body, { key: 'Backspace' })
    expect(flowNode('b1.send')).not.toBeNull()
    expect(useWorkflow.getState().workflow).toEqual(workflow())
  })

  it('the menu shows no edit commands', async () => {
    canvas()
    await screen.findByText('send reference')
    fireEvent.contextMenu(document.querySelector('.react-flow__pane')!)
    for (const name of ['Duplicate', 'Remove from canvas', 'Group', 'Ungroup', 'Delete…', 'Rename…']) {
      expect(screen.queryByRole('menuitem', { name })).toBeNull()
    }
    expect(screen.getByRole('menuitem', { name: 'Close box' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('menuitem', { name: 'Close box' }))
    expect(useWorkflow.getState().openPath).toEqual([])
  })

  it('a selected inner node shows in the Inspector, without editing', async () => {
    render(<Inspector />)
    act(() => useWorkflow.getState().select('b1.send'))
    expect(await screen.findByText('send reference')).toBeInTheDocument()
    expect(screen.getByText('lib:send_ref@1')).toBeInTheDocument()
    expect(screen.queryByRole('textbox', { name: 'Node title' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Duplicate' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Run this node' })).toBeNull()
  })
})

describe('the breadcrumb', () => {
  const crumbs = () => screen.getByRole('navigation', { name: 'Box path' })

  it('reads <workflow> › <box> · read-only and grows with a nested box', async () => {
    render(<TopBar />)
    expect(screen.queryByRole('navigation', { name: 'Box path' })).toBeNull()
    await act(() => useWorkflow.getState().openBox('b1'))
    expect(crumbs().textContent).toBe('marketing-video › comfyui_render[local][v1] · read-only')
    await act(() => useWorkflow.getState().openBox('g2'))
    expect(crumbs().textContent).toBe('marketing-video › comfyui_render[local][v1] › Fetch · read-only')
  })

  it('clicking an earlier step goes back to it', async () => {
    render(<TopBar />)
    await act(() => useWorkflow.getState().openBox('b1'))
    await act(() => useWorkflow.getState().openBox('g2'))
    fireEvent.click(screen.getByRole('button', { name: 'comfyui_render[local][v1]' }))
    expect(useWorkflow.getState().openPath).toEqual(['b1'])
    await waitFor(() => expect(crumbs().textContent).toBe('marketing-video › comfyui_render[local][v1] · read-only'))
    fireEvent.click(screen.getByRole('button', { name: 'marketing-video' }))
    expect(useWorkflow.getState().openPath).toEqual([])
    expect(screen.queryByRole('navigation', { name: 'Box path' })).toBeNull()
  })
})
