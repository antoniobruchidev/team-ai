import { ReactFlowProvider } from '@xyflow/react'
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { libraryVersion: vi.fn() } }
})

import { api } from '../api/client'
import BaseNode from '../components/nodes/BaseNode'
import { clearMasterGraphs } from '../components/nodes/NodeNotices'
import { useLibrary } from '../store/library'
import { boxRunStatus, initialRunData, useRun, type NodeRunState } from '../store/run'
import { useWorkflow } from '../store/workflow'
import type { NodeTypeInfo, PortInfo, WfNode } from '../types'

const port = (name: string, type: string, required = true): PortInfo => ({ name, type, required, many: false })
const shout = (version: number): NodeTypeInfo => ({
  name: `lib:shout@${version}`, family: 'library', title: 'Shout', description: '', inputs: [], outputs: [],
  config_schema: {}, ui: {}, library: { name: 'shout', version, effect: 'read', secrets: [], packages: [] },
})
const master = (version: number): NodeTypeInfo => ({
  name: `lib:render@${version}`, family: 'library', title: 'Render', description: '',
  inputs: [port('prompt', 'text'), port('reference', 'image', false)], outputs: [port('image', 'image')],
  config_schema: {}, ui: {},
  library: {
    name: 'render', version, effect: 'read', secrets: [], packages: [], family: 'image', variant: 'comfyui',
    registry_name: `image[comfyui][v${version}]`, master: true, inside: 3,
  },
})
const GROUP: NodeTypeInfo = {
  name: 'group', family: 'box', title: 'Group', description: '', inputs: [], outputs: [],
  config_schema: {}, ui: { color: '#a070ff' },
}
const inner = (id: string, type: string) => ({ id, type, title: '', position: { x: 0, y: 0 }, config: {} })
const graph = (types: string[]) => ({ nodes: types.map((t, i) => inner(`n${i}`, t)), edges: [], inputs: [], outputs: [] })

const groupNode = (types: string[] = ['text', 'text']): WfNode => ({
  id: 'b1', type: 'group', title: 'My box', position: { x: 0, y: 0 }, config: graph(types),
})
const masterNode = (version = 1): WfNode => ({ id: 'b1', type: `lib:render@${version}`, title: '', position: { x: 0, y: 0 }, config: {} })

function card(node: WfNode, info: NodeTypeInfo | undefined, inputs: PortInfo[] = info?.inputs ?? [], outputs = info?.outputs ?? []) {
  const data = { node, info, ports: { inputs, outputs } }
  return render(
    <ReactFlowProvider>
      <BaseNode {...({ id: node.id, data, selected: false } as unknown as Parameters<typeof BaseNode>[0])} />
    </ReactFlowProvider>,
  )
}

const state = (status: NodeRunState['status']): NodeRunState => ({ status, iteration: 1, chunks: '' })

beforeEach(() => {
  clearMasterGraphs()
  vi.mocked(api.libraryVersion).mockReset()
  vi.mocked(api.libraryVersion).mockResolvedValue({ spec: { graph: graph(['text']) } as never, version: 1 })
  useWorkflow.setState({ ...useWorkflow.getInitialState(), registry: [GROUP, master(1), shout(1)] })
  useLibrary.setState(useLibrary.getInitialState(), true)
  useRun.setState({ ...initialRunData() })
})
afterEach(cleanup)

describe('the box on the canvas', () => {
  it('a master node shows a purple box, its title, registry name and inside count', () => {
    const { container } = card(masterNode(), master(1))
    expect(container.querySelector('.hnode.hnode-box')).not.toBeNull()
    expect(screen.getByText('Render')).toBeInTheDocument()
    expect(screen.getByText('image[comfyui][v1]')).toBeInTheDocument()
    expect(screen.getByText('3 inside')).toBeInTheDocument()
    expect(screen.queryByText('not published')).toBeNull()
  })

  it('lists optional inputs with ?', () => {
    card(masterNode(), master(1))
    expect(screen.getByText('reference?')).toBeInTheDocument()
    expect(screen.getByText('prompt')).toBeInTheDocument()
    expect(screen.getByText('image')).toBeInTheDocument()
  })

  it('a group shows its title, its inside count and the tag not published', () => {
    const { container } = card(groupNode(), GROUP, [port('in', 'text', false)], [port('out', 'text')])
    expect(container.querySelector('.hnode-box')).not.toBeNull()
    expect(screen.getByText('My box')).toBeInTheDocument()
    expect(screen.getByText('2 inside')).toBeInTheDocument()
    expect(screen.getByText('not published')).toBeInTheDocument()
    expect(screen.getByText('in?')).toBeInTheDocument()
  })

  it('a plain node is no box and keeps its port names bare', () => {
    const { container } = card(inner('t', 'text'), undefined, [port('opt', 'text', false)])
    expect(container.querySelector('.hnode-box')).toBeNull()
    expect(screen.getByText('opt')).toBeInTheDocument()
  })

  it('shows the combined run state of the nodes inside it', () => {
    useRun.setState({ nodes: { 'b1.a': state('done'), 'b1.b': state('running'), 'b10.x': state('failed') } })
    const { container } = card(groupNode(), GROUP)
    expect(container.querySelector('.hnode')).toHaveClass('node-running')
    expect(container.querySelector('.hnode')).not.toHaveClass('node-failed')
  })
})

describe('boxRunStatus', () => {
  it('orders error, then running, then waiting, then done', () => {
    const of = (...s: NodeRunState['status'][]) =>
      boxRunStatus(Object.fromEntries(s.map((x, i) => [`b1.n${i}`, state(x)])), 'b1')
    expect(of('done', 'waiting', 'running', 'failed')).toBe('failed')
    expect(of('done', 'waiting', 'running')).toBe('running')
    expect(of('done', 'waiting')).toBe('waiting')
    expect(of('done', 'idle')).toBe('done')
    expect(of('idle')).toBe('idle')
    expect(of()).toBe('idle')
  })

  it('counts nested path ids and only those under the box', () => {
    expect(boxRunStatus({ 'b1.inner.x': state('failed'), b1: state('done') }, 'b1')).toBe('failed')
    expect(boxRunStatus({ 'b10.x': state('failed') }, 'b1')).toBe('idle')
  })
})

describe('box notices', () => {
  it('a group says newer inside when a pinned inner node has a newer version', async () => {
    useWorkflow.setState({ registry: [GROUP, shout(1), shout(2)] })
    card(groupNode(['text', 'lib:shout@1']), GROUP)
    expect(await screen.findByText('newer inside')).toBeInTheDocument()
  })

  it('looks inside nested groups too', async () => {
    useWorkflow.setState({ registry: [GROUP, shout(1), shout(2)] })
    const node = groupNode()
    node.config = { ...graph([]), nodes: [{ ...inner('g2', 'group'), config: graph(['lib:shout@1']) }] }
    card(node, GROUP)
    expect(await screen.findByText('newer inside')).toBeInTheDocument()
  })

  it('a group pinned to the latest says nothing', () => {
    useWorkflow.setState({ registry: [GROUP, shout(1), shout(2)] })
    card(groupNode(['lib:shout@2']), GROUP)
    expect(screen.queryByText('newer inside')).toBeNull()
  })

  it('a master reads its pinned graph and says newer inside', async () => {
    useWorkflow.setState({ registry: [master(1), shout(1), shout(2)] })
    vi.mocked(api.libraryVersion).mockResolvedValue({ spec: { graph: graph(['lib:shout@1']) } as never, version: 1 })
    card(masterNode(), master(1))
    expect(await screen.findByText('newer inside')).toBeInTheDocument()
    expect(api.libraryVersion).toHaveBeenCalledWith('render', 1)
  })

  it('a master keeps the newer-version notice of its own', async () => {
    useWorkflow.setState({ registry: [master(1), master(2), shout(1)] })
    card(masterNode(), master(1))
    expect(screen.getByText('image[comfyui][v1] (latest v2)')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Use v2' })).toBeInTheDocument()
  })

  it('two cards of the same master version fetch its graph once', async () => {
    useWorkflow.setState({ registry: [master(1), shout(1), shout(2)] })
    vi.mocked(api.libraryVersion).mockResolvedValue({ spec: { graph: graph(['lib:shout@1']) } as never, version: 1 })
    card(masterNode(), master(1))
    card({ ...masterNode(), id: 'b2' }, master(1))
    await vi.waitFor(() => expect(screen.getAllByText('newer inside')).toHaveLength(2))
    expect(api.libraryVersion).toHaveBeenCalledTimes(1)
  })

  it('a failed fetch is not kept: the next card tries again', async () => {
    useWorkflow.setState({ registry: [master(1), shout(1), shout(2)] })
    vi.mocked(api.libraryVersion).mockRejectedValueOnce(new Error('down'))
    vi.mocked(api.libraryVersion).mockResolvedValue({ spec: { graph: graph(['lib:shout@1']) } as never, version: 1 })
    const first = card(masterNode(), master(1))
    await vi.waitFor(() => expect(api.libraryVersion).toHaveBeenCalledTimes(1))
    await new Promise((r) => setTimeout(r, 0))
    expect(screen.queryByText('newer inside')).toBeNull()
    first.unmount()
    card(masterNode(), master(1))
    expect(await screen.findByText('newer inside')).toBeInTheDocument()
    expect(api.libraryVersion).toHaveBeenCalledTimes(2)
  })
})
