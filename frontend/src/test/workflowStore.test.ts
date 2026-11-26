import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { NodeTypeInfo, PortInfo, WfEdge, Workflow, WorkflowResult } from '../types'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: {
      nodes: vi.fn(),
      ports: vi.fn(),
      workflow: vi.fn(),
      saveWorkflow: vi.fn(),
      groupNodes: vi.fn(),
      ungroupNode: vi.fn(),
    },
  }
})

vi.mock('../api/ws', () => ({ connectWorkflow: vi.fn(() => ({ close: vi.fn() })) }))

import { ApiError, api } from '../api/client'
import { useToasts } from '../store/toasts'
import { isBackEdge, useWorkflow } from '../store/workflow'

const port = (name: string, type: string, required = true, many = false): PortInfo => ({
  name, type, required, many,
})

const REGISTRY: NodeTypeInfo[] = [
  {
    name: 'goal', family: 'goal', title: 'Goal', description: '',
    inputs: [port('result', 'any', false)], outputs: [port('goal', 'json')],
    config_schema: { properties: { objective: { type: 'string', default: '' } } },
    ui: { color: '#ffffff' },
  },
  {
    name: 'text', family: 'context', title: 'Text', description: '',
    inputs: [], outputs: [port('text', 'text')],
    config_schema: { properties: { text: { type: 'string', default: 'hello' } } },
    ui: { color: '#7c9cff' },
  },
  {
    name: 'num', family: 'code', title: 'Num', description: '',
    inputs: [port('text', 'text')], outputs: [port('n', 'number')],
    config_schema: {
      properties: {
        k: { type: 'integer', default: 3 },
        opts: { type: 'object', default: { a: 1 } },
        nodefault: { type: 'string' },
      },
    },
    ui: { color: '#4cc38a' },
  },
]

const mocked = vi.mocked(api)

function staticPorts(type: string) {
  const t = REGISTRY.find((r) => r.name === type)!
  return { inputs: t.inputs, outputs: t.outputs }
}

function baseWorkflow(): Workflow {
  return {
    version: 1, name: 'W', slug: 'w',
    nodes: [{ id: 'goal', type: 'goal', title: '', position: { x: 0, y: 0 }, config: {} }],
    edges: [],
    settings: { concurrency: 4, max_iterations_per_node: 20 }, revision: 0,
  }
}

async function setup(wf: Workflow = baseWorkflow()) {
  mocked.nodes.mockResolvedValue(REGISTRY)
  mocked.workflow.mockResolvedValue({ workflow: wf, issues: [] })
  await useWorkflow.getState().loadRegistry()
  await useWorkflow.getState().open(wf.slug)
}

const flush = () => new Promise<void>((r) => setTimeout(r, 0))

beforeEach(() => {
  useWorkflow.setState(useWorkflow.getInitialState(), true)
  mocked.ports.mockImplementation(async (type) => staticPorts(type))
  mocked.saveWorkflow.mockImplementation(async (wf) => ({ workflow: wf, issues: [] }))
})

afterEach(() => {
  vi.useRealTimers()
  vi.clearAllMocks()
})

describe('workflow store', () => {
  it('addNode assigns unique id and default config from schema defaults', async () => {
    await setup()
    const a = useWorkflow.getState().addNode('num', { x: 10, y: 20 })
    const b = useWorkflow.getState().addNode('num', { x: 30, y: 40 })
    expect(a).not.toBe(b)
    expect(a.startsWith('num-')).toBe(true)
    const nodes = useWorkflow.getState().workflow!.nodes
    expect(new Set(nodes.map((n) => n.id)).size).toBe(nodes.length)
    const node = nodes.find((n) => n.id === a)!
    expect(node.config).toEqual({ k: 3, opts: { a: 1 } })
    expect(node.position).toEqual({ x: 10, y: 20 })
    expect(useWorkflow.getState().dirty).toBe(true)
    await flush()
    expect(mocked.ports).toHaveBeenCalledWith('num', { k: 3, opts: { a: 1 } })
    expect(useWorkflow.getState().portsByNode[a]).toEqual(staticPorts('num'))
  })

  it('connect rejects number→text', async () => {
    await setup()
    const s = useWorkflow.getState()
    const n1 = s.addNode('num', { x: 0, y: 0 })
    const n2 = s.addNode('num', { x: 0, y: 0 })
    const t1 = s.addNode('text', { x: 0, y: 0 })
    // number output into a text input: mismatch
    expect(s.connect({ source: n1, source_port: 'n', target: n2, target_port: 'text' })).toBe(false)
    // unknown port
    expect(s.connect({ source: t1, source_port: 'text', target: n2, target_port: 'nope' })).toBe(false)
    expect(useWorkflow.getState().workflow!.edges).toHaveLength(0)
    // matching types are accepted, but only once on a non-many port
    expect(s.connect({ source: t1, source_port: 'text', target: n2, target_port: 'text' })).toBe(true)
    const t2 = s.addNode('text', { x: 0, y: 0 })
    expect(s.connect({ source: t2, source_port: 'text', target: n2, target_port: 'text' })).toBe(false)
    const edges = useWorkflow.getState().workflow!.edges
    expect(edges).toEqual([
      {
        id: `${t1}:text->${n2}:text`, source: t1, source_port: 'text',
        target: n2, target_port: 'text', kind: 'data', back: false,
      },
    ])
  })

  it('connect allows any', async () => {
    await setup()
    const s = useWorkflow.getState()
    const n1 = s.addNode('num', { x: 0, y: 0 })
    expect(s.connect({ source: n1, source_port: 'n', target: 'goal', target_port: 'result' })).toBe(true)
    expect(useWorkflow.getState().workflow!.edges.map((e) => e.id)).toEqual([`${n1}:n->goal:result`])
  })

  it('removeNode refuses goal', async () => {
    await setup()
    const s = useWorkflow.getState()
    const n1 = s.addNode('num', { x: 0, y: 0 })
    s.connect({ source: n1, source_port: 'n', target: 'goal', target_port: 'result' })
    s.removeNode('goal')
    expect(useWorkflow.getState().workflow!.nodes.map((n) => n.id)).toContain('goal')
    expect(useWorkflow.getState().workflow!.edges).toHaveLength(1)
    s.removeNode(n1)
    expect(useWorkflow.getState().workflow!.nodes.map((n) => n.id)).toEqual(['goal'])
    expect(useWorkflow.getState().workflow!.edges).toHaveLength(0)
  })

  it('duplicateNode copies type, title, config and notes beside the original, without edges', async () => {
    await setup()
    const s = useWorkflow.getState()
    const n1 = s.addNode('num', { x: 100, y: 200 })
    s.updateConfig(n1, { k: 7 })
    s.setTitle(n1, 'Seven')
    s.setNotes(n1, 'keep me')
    s.connect({ source: n1, source_port: 'n', target: 'goal', target_port: 'result' })
    const copy = s.duplicateNode(n1)!
    const nodes = useWorkflow.getState().workflow!.nodes
    const original = nodes.find((n) => n.id === n1)!
    const dup = nodes.find((n) => n.id === copy)!
    expect(copy).not.toBe(n1)
    expect({ ...dup, id: n1, position: original.position }).toEqual(original)
    expect(dup.config).not.toBe(original.config) // a copy, not shared
    expect(dup.position).toEqual({ x: 140, y: 240 })
    expect(useWorkflow.getState().workflow!.edges).toHaveLength(1)
    expect(useWorkflow.getState().selectedId).toBe(copy)
  })

  it('duplicateNode refuses goal and operator', async () => {
    await setup()
    expect(useWorkflow.getState().duplicateNode('goal')).toBeNull()
    expect(useWorkflow.getState().workflow!.nodes.map((n) => n.id)).toEqual(['goal'])
  })

  it('updateConfig prunes edge when port disappears', async () => {
    await setup()
    const s = useWorkflow.getState()
    const t1 = s.addNode('text', { x: 0, y: 0 })
    const n1 = s.addNode('num', { x: 0, y: 0 })
    await flush()
    expect(s.connect({ source: t1, source_port: 'text', target: n1, target_port: 'text' })).toBe(true)
    mocked.ports.mockImplementation(async (type) =>
      type === 'num' ? { inputs: [], outputs: [port('n', 'number')] } : staticPorts(type),
    )
    useWorkflow.getState().updateConfig(n1, { k: 5 })
    expect(useWorkflow.getState().workflow!.nodes.find((n) => n.id === n1)!.config).toEqual({
      k: 5, opts: { a: 1 },
    })
    expect(useWorkflow.getState().dirty).toBe(true)
    await vi.waitFor(() => expect(mocked.ports).toHaveBeenLastCalledWith('num', { k: 5, opts: { a: 1 } }))
    await flush()
    expect(useWorkflow.getState().portsByNode[n1].inputs).toEqual([])
    expect(useWorkflow.getState().workflow!.edges).toHaveLength(0)
  })

  it('ports refresh is debounced per node', async () => {
    vi.useFakeTimers()
    await setup()
    const n1 = useWorkflow.getState().addNode('num', { x: 0, y: 0 })
    await vi.advanceTimersByTimeAsync(0)
    mocked.ports.mockClear()
    for (let k = 0; k < 5; k++) useWorkflow.getState().updateConfig(n1, { k })
    await vi.advanceTimersByTimeAsync(299)
    expect(mocked.ports).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(mocked.ports).toHaveBeenCalledTimes(1)
    expect(mocked.ports).toHaveBeenCalledWith('num', { k: 4, opts: { a: 1 } })
  })

  it('save is debounced to one PUT', async () => {
    vi.useFakeTimers()
    await setup()
    const n1 = useWorkflow.getState().addNode('num', { x: 0, y: 0 })
    for (let k = 0; k < 5; k++) useWorkflow.getState().updateConfig(n1, { k })
    await vi.advanceTimersByTimeAsync(499)
    expect(mocked.saveWorkflow).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(mocked.saveWorkflow).toHaveBeenCalledTimes(1)
    const sent = mocked.saveWorkflow.mock.calls[0][0]
    expect(sent.nodes.find((n) => n.id === n1)!.config.k).toBe(4)
    await vi.advanceTimersByTimeAsync(1000)
    expect(mocked.saveWorkflow).toHaveBeenCalledTimes(1)
    expect(useWorkflow.getState().dirty).toBe(false)
    expect(useWorkflow.getState().saving).toBe(false)
  })

  it('edit during in-flight save keeps dirty and issues a second PUT', async () => {
    vi.useFakeTimers()
    await setup()
    let resolveFirst!: (r: WorkflowResult) => void
    mocked.saveWorkflow.mockImplementationOnce(
      () => new Promise<WorkflowResult>((resolve) => (resolveFirst = resolve)),
    )
    const n1 = useWorkflow.getState().addNode('num', { x: 0, y: 0 })
    await vi.advanceTimersByTimeAsync(500)
    expect(mocked.saveWorkflow).toHaveBeenCalledTimes(1)
    expect(useWorkflow.getState().saving).toBe(true)

    useWorkflow.getState().updateConfig(n1, { k: 9 })
    const first = mocked.saveWorkflow.mock.calls[0][0]
    resolveFirst({ workflow: first, issues: [] })
    await vi.advanceTimersByTimeAsync(0)
    expect(useWorkflow.getState().dirty).toBe(true)

    await vi.advanceTimersByTimeAsync(500)
    expect(mocked.saveWorkflow).toHaveBeenCalledTimes(2)
    const second = mocked.saveWorkflow.mock.calls[1][0]
    expect(second.nodes.find((n) => n.id === n1)!.config.k).toBe(9)
    expect(useWorkflow.getState().dirty).toBe(false)
  })

  it('save 400 keeps dirty and stores detail.issues', async () => {
    await setup()
    const issues = [{ level: 'error' as const, message: 'type mismatch', node_id: null, edge_id: 'e1' }]
    mocked.saveWorkflow.mockRejectedValueOnce(new ApiError(400, { issues }))
    useWorkflow.getState().addNode('num', { x: 0, y: 0 })
    await useWorkflow.getState().save()
    const s = useWorkflow.getState()
    expect(s.dirty).toBe(true)
    expect(s.saving).toBe(false)
    expect(s.issues).toEqual(issues)
  })

  it('isBackEdge detects loop retry and explicit back flag', () => {
    const wf: Workflow = {
      ...baseWorkflow(),
      nodes: [
        ...baseWorkflow().nodes,
        { id: 'loop1', type: 'loop', title: '', position: { x: 0, y: 0 }, config: {} },
        { id: 'llm1', type: 'llm_call', title: '', position: { x: 0, y: 0 }, config: {} },
      ],
    }
    const edge = (source: string, source_port: string, back = false): WfEdge => ({
      id: `${source}:${source_port}`, source, source_port, target: 'llm1', target_port: 'input',
      kind: 'data', back,
    })
    expect(isBackEdge(edge('loop1', 'retry'), wf)).toBe(true)
    expect(isBackEdge(edge('loop1', 'done'), wf)).toBe(false)
    expect(isBackEdge(edge('llm1', 'retry'), wf)).toBe(false)
    expect(isBackEdge(edge('llm1', 'text', true), wf)).toBe(true)
    expect(isBackEdge(edge('llm1', 'text'), wf)).toBe(false)
  })

  it('pruning an edge records a warning issue', async () => {
    await setup()
    const s = useWorkflow.getState()
    const t1 = s.addNode('text', { x: 0, y: 0 })
    const n1 = s.addNode('num', { x: 0, y: 0 })
    await flush()
    expect(s.connect({ source: t1, source_port: 'text', target: n1, target_port: 'text' })).toBe(true)
    const edgeId = useWorkflow.getState().workflow!.edges[0].id
    mocked.ports.mockImplementation(async (type) =>
      type === 'num' ? { inputs: [], outputs: [port('n', 'number')] } : staticPorts(type),
    )
    useWorkflow.getState().updateConfig(n1, { k: 5 })
    await vi.waitFor(() => expect(useWorkflow.getState().workflow!.edges).toHaveLength(0))
    const expected = {
      level: 'warning', message: `removed edge ${edgeId}: port text no longer exists`,
      node_id: null, edge_id: edgeId,
    }
    expect(useWorkflow.getState().issues).toContainEqual(expected)
    // the warning survives the save that persists the pruned workflow
    await useWorkflow.getState().save()
    expect(useWorkflow.getState().issues).toContainEqual(expected)
  })

  it('toggleBack flips the flag and marks dirty', async () => {
    vi.useFakeTimers()
    await setup()
    const s = useWorkflow.getState()
    const t1 = s.addNode('text', { x: 0, y: 0 })
    const n1 = s.addNode('num', { x: 0, y: 0 })
    await vi.advanceTimersByTimeAsync(600)
    expect(s.connect({ source: t1, source_port: 'text', target: n1, target_port: 'text' })).toBe(true)
    await vi.advanceTimersByTimeAsync(600)
    mocked.saveWorkflow.mockClear()
    expect(useWorkflow.getState().dirty).toBe(false)
    const id = useWorkflow.getState().workflow!.edges[0].id
    useWorkflow.getState().toggleBack(id)
    expect(useWorkflow.getState().workflow!.edges[0].back).toBe(true)
    expect(useWorkflow.getState().dirty).toBe(true)
    useWorkflow.getState().toggleBack(id)
    expect(useWorkflow.getState().workflow!.edges[0].back).toBe(false)
    await vi.advanceTimersByTimeAsync(500)
    expect(mocked.saveWorkflow).toHaveBeenCalledTimes(1)
    useWorkflow.getState().toggleBack('nope') // unknown edge: no-op
    expect(useWorkflow.getState().dirty).toBe(false)
  })

  it('connect allows a forward edge beside an existing back-edge', async () => {
    await setup()
    const s = useWorkflow.getState()
    const t1 = s.addNode('text', { x: 0, y: 0 })
    const t2 = s.addNode('text', { x: 0, y: 0 })
    const t3 = s.addNode('text', { x: 0, y: 0 })
    const n1 = s.addNode('num', { x: 0, y: 0 })
    await flush()
    expect(s.connect({ source: t1, source_port: 'text', target: n1, target_port: 'text' })).toBe(true)
    s.toggleBack(useWorkflow.getState().workflow!.edges[0].id)
    // the port's only edge is a back-edge, so a forward edge may join it...
    expect(s.connect({ source: t2, source_port: 'text', target: n1, target_port: 'text' })).toBe(true)
    // ...but only one forward edge on a many=false port
    expect(s.connect({ source: t3, source_port: 'text', target: n1, target_port: 'text' })).toBe(false)
    expect(useWorkflow.getState().workflow!.edges.map((e) => e.back)).toEqual([true, false])
  })
})

describe('storage ports', () => {
  it('storage connects only to storage', async () => {
    const extra: NodeTypeInfo[] = [
      {
        name: 'store', family: 'io', title: 'Storage', description: '',
        inputs: [], outputs: [port('files', 'storage')], config_schema: { properties: {} }, ui: { color: '#fff' },
      },
      {
        name: 'sink', family: 'code', title: 'Sink', description: '',
        inputs: [port('any_in', 'any'), port('vault', 'storage')], outputs: [port('out', 'any')],
        config_schema: { properties: {} }, ui: { color: '#fff' },
      },
    ]
    mocked.nodes.mockResolvedValue([...REGISTRY, ...extra])
    mocked.workflow.mockResolvedValue({ workflow: baseWorkflow(), issues: [] })
    mocked.ports.mockImplementation(async (type) => {
      const t = [...REGISTRY, ...extra].find((r) => r.name === type)!
      return { inputs: t.inputs, outputs: t.outputs }
    })
    await useWorkflow.getState().loadRegistry()
    await useWorkflow.getState().open('w')
    const s = useWorkflow.getState()
    const st = s.addNode('store', { x: 0, y: 0 })
    const sk = s.addNode('sink', { x: 0, y: 0 })
    const tx = s.addNode('text', { x: 0, y: 0 })
    await flush()
    expect(s.connect({ source: st, source_port: 'files', target: sk, target_port: 'any_in' })).toBe(false)
    expect(s.connect({ source: tx, source_port: 'text', target: sk, target_port: 'vault' })).toBe(false)
    const sk2 = s.addNode('sink', { x: 0, y: 0 })
    await flush()
    expect(s.connect({ source: sk2, source_port: 'out', target: sk, target_port: 'vault' })).toBe(false)
    expect(s.connect({ source: st, source_port: 'files', target: sk, target_port: 'vault' })).toBe(true)
  })
})

describe('canConnect', () => {
  const extra: NodeTypeInfo[] = [
    {
      name: 'store', family: 'io', title: 'Storage', description: '',
      inputs: [], outputs: [port('files', 'storage')], config_schema: { properties: {} }, ui: { color: '#fff' },
    },
    {
      name: 'sink', family: 'code', title: 'Sink', description: '',
      inputs: [port('any_in', 'any'), port('vault', 'storage')], outputs: [port('out', 'any')],
      config_schema: { properties: {} }, ui: { color: '#fff' },
    },
    {
      name: 'tool', family: 'code', title: 'Tool', description: '',
      inputs: [], outputs: [port('out', 'text')], config_schema: { properties: {} }, ui: { color: '#fff' },
    },
    {
      name: 'agent', family: 'agent', title: 'Agent', description: '', accepts_tools: true,
      inputs: [port('prompt', 'text', false)], outputs: [port('out', 'text')],
      config_schema: { properties: {} }, ui: { color: '#fff' },
    },
  ]

  async function arrange() {
    const all = [...REGISTRY, ...extra]
    mocked.nodes.mockResolvedValue(all)
    mocked.workflow.mockResolvedValue({ workflow: baseWorkflow(), issues: [] })
    mocked.ports.mockImplementation(async (type) => {
      const t = all.find((r) => r.name === type)!
      return { inputs: t.inputs, outputs: t.outputs }
    })
    await useWorkflow.getState().loadRegistry()
    await useWorkflow.getState().open('w')
    const s = useWorkflow.getState()
    const ids = {
      tx: s.addNode('text', { x: 0, y: 0 }),
      tx2: s.addNode('text', { x: 0, y: 0 }),
      nm: s.addNode('num', { x: 0, y: 0 }),
      st: s.addNode('store', { x: 0, y: 0 }),
      sk: s.addNode('sink', { x: 0, y: 0 }),
      t1: s.addNode('tool', { x: 0, y: 0 }),
      a1: s.addNode('agent', { x: 0, y: 0 }),
      a2: s.addNode('agent', { x: 0, y: 0 }),
    }
    await flush()
    return ids
  }

  const e = (source: string, source_port: string, target: string, target_port: string) => ({
    source, source_port, target, target_port,
  })

  it('agrees with connect and changes nothing', async () => {
    const cases = (i: Record<string, string>) => [
      e(i.nm, 'n', i.nm, 'text'), // number -> text
      e(i.tx, 'text', i.nm, 'text'), // fine
      e(i.tx, 'text', i.sk, 'any_in'), // any
      e(i.tx, 'text', i.sk, 'vault'), // storage mismatch
      e(i.st, 'files', i.sk, 'vault'), // storage
      e(i.t1, 'tool', i.a1, 'tools'), // tool -> tools
      e(i.t1, 'tool', i.t1, 'tools'), // self
      e('goal', 'tool', i.a1, 'tools'), // goal source
      e(i.t1, 'tool', i.tx, 'tools'), // target takes no tools
    ]
    for (let k = 0; k < 9; k++) {
      useWorkflow.setState(useWorkflow.getInitialState(), true)
      const req = cases(await arrange())[k]
      const before = useWorkflow.getState().workflow!.edges
      const undo = useWorkflow.getState().canUndo
      const can = useWorkflow.getState().canConnect(req)
      expect(useWorkflow.getState().workflow!.edges).toBe(before)
      expect(useWorkflow.getState().canUndo).toBe(undo)
      expect(useWorkflow.getState().connect(req)).toBe(can)
    }
  })

  it('refuses duplicates, a taken single input and a tool cycle, like connect', async () => {
    const i = await arrange()
    const s = useWorkflow.getState()
    const w = e(i.tx, 'text', i.nm, 'text')
    expect(s.canConnect(w)).toBe(true)
    expect(s.connect(w)).toBe(true)
    expect(useWorkflow.getState().canConnect(w)).toBe(false) // duplicate
    expect(useWorkflow.getState().canConnect(e(i.tx2, 'text', i.nm, 'text'))).toBe(false) // taken
    expect(useWorkflow.getState().connect(e(i.tx2, 'text', i.nm, 'text'))).toBe(false)
    const ab = e(i.a1, 'tool', i.a2, 'tools')
    expect(useWorkflow.getState().canConnect(ab)).toBe(true)
    expect(useWorkflow.getState().connect(ab)).toBe(true)
    const ba = e(i.a2, 'tool', i.a1, 'tools')
    expect(useWorkflow.getState().canConnect(ba)).toBe(false) // cycle
    expect(useWorkflow.getState().connect(ba)).toBe(false)
  })

  it('is false while a box is open', async () => {
    const i = await arrange()
    const w = e(i.tx, 'text', i.nm, 'text')
    expect(useWorkflow.getState().canConnect(w)).toBe(true)
    useWorkflow.setState({ openPath: ['b1'] })
    expect(useWorkflow.getState().canConnect(w)).toBe(false)
  })
})

describe('group and ungroup', () => {
  const boxed = (): Workflow => ({
    ...baseWorkflow(),
    revision: 5,
    nodes: [
      ...baseWorkflow().nodes,
      { id: 'b1', type: 'group', title: 'Group', position: { x: 0, y: 0 }, config: { nodes: [], edges: [], inputs: [], outputs: [] } },
    ],
  })

  it('group saves pending edits first, then replaces the workflow with the one returned', async () => {
    await setup()
    const order: string[] = []
    mocked.saveWorkflow.mockImplementation(async (wf) => {
      order.push('save')
      return { workflow: { ...wf, revision: wf.revision + 1 }, issues: [] }
    })
    mocked.groupNodes.mockImplementation(async () => {
      order.push('group')
      return { workflow: boxed(), box: 'b1' }
    })
    const s = useWorkflow.getState()
    const a = s.addNode('text', { x: 0, y: 0 })
    const b = s.addNode('text', { x: 0, y: 0 })
    await useWorkflow.getState().group([a, b])
    expect(order).toEqual(['save', 'group'])
    expect(mocked.groupNodes).toHaveBeenCalledWith('w', [a, b], 'Group')
    const st = useWorkflow.getState()
    expect(st.workflow!.nodes.map((n) => n.id)).toEqual(['goal', 'b1'])
    expect(st.revision).toBe(5)
    expect(st.dirty).toBe(false)
  })

  it('ungroup saves first and adopts the returned workflow', async () => {
    await setup(boxed())
    const back: Workflow = {
      ...baseWorkflow(), revision: 7,
      nodes: [...baseWorkflow().nodes, { id: 't1', type: 'text', title: '', position: { x: 0, y: 0 }, config: {} }],
    }
    mocked.ungroupNode.mockResolvedValue({ workflow: back })
    // as the backend does: a saved edit gets the next revision
    mocked.saveWorkflow.mockImplementation(async (wf) => ({ workflow: { ...wf, revision: wf.revision + 1 }, issues: [] }))
    useWorkflow.getState().moveNode('b1', { x: 5, y: 5 })
    await useWorkflow.getState().ungroup('b1')
    expect(mocked.saveWorkflow).toHaveBeenCalledTimes(1)
    expect(mocked.ungroupNode).toHaveBeenCalledWith('w', 'b1')
    expect(useWorkflow.getState().workflow!.nodes.map((n) => n.id)).toEqual(['goal', 't1'])
    expect(useWorkflow.getState().revision).toBe(7)
  })

  it('a 400 shows its detail in the issues and keeps the workflow', async () => {
    await setup()
    mocked.groupNodes.mockRejectedValue(new ApiError(400, 'a tool wire crosses the selection: e1'))
    await useWorkflow.getState().group(['goal', 'x'])
    expect(useWorkflow.getState().issues.map((i) => i.message)).toContain('a tool wire crosses the selection: e1')
    expect(useWorkflow.getState().workflow!.nodes.map((n) => n.id)).toEqual(['goal'])
    mocked.ungroupNode.mockRejectedValue(
      new ApiError(400, { issues: [{ level: 'error', message: 'bad wire', node_id: null, edge_id: null }] }),
    )
    await useWorkflow.getState().ungroup('goal')
    expect(useWorkflow.getState().issues.map((i) => i.message)).toContain('bad wire')
  })

  it('the echo of our own group before the reply makes no toast and is adopted once', async () => {
    await setup()
    useToasts.setState({ items: [] })
    const adopted: number[] = []
    const unsub = useWorkflow.subscribe((st, was) => {
      if (st.revision !== was.revision) adopted.push(st.revision)
    })
    mocked.groupNodes.mockImplementation(async () => {
      useWorkflow.getState().applyRemote({ type: 'workflow_changed', revision: 5, by: 'owner', workflow: boxed() })
      return { workflow: boxed(), box: 'b1' }
    })
    await useWorkflow.getState().group(['goal', 'x'])
    unsub()
    expect(useToasts.getState().items).toEqual([])
    expect(adopted).toEqual([5])
    expect(useWorkflow.getState().workflow!.nodes.map((n) => n.id)).toEqual(['goal', 'b1'])
  })

  it('an edit made while the group is in flight survives and is saved', async () => {
    await setup()
    mocked.groupNodes.mockImplementation(async () => {
      useWorkflow.getState().moveNode('goal', { x: 9, y: 9 })
      return { workflow: boxed(), box: 'b1' }
    })
    await useWorkflow.getState().group(['goal', 'x'])
    const st = useWorkflow.getState()
    expect(st.workflow!.nodes.map((n) => n.id)).toEqual(['goal', 'b1'])
    expect(st.workflow!.nodes[0].position).toEqual({ x: 9, y: 9 })
    expect(st.revision).toBe(5)
    expect(st.dirty).toBe(true)
    await vi.waitFor(() => {
      const sent = mocked.saveWorkflow.mock.calls.map(([wf]) => wf)
      expect(sent.some((wf) => wf.revision === 5 && wf.nodes.find((n) => n.id === 'goal')!.position.x === 9 &&
        wf.nodes.some((n) => n.id === 'b1'))).toBe(true)
    }, { timeout: 2000 })
  })
})

describe('undo', () => {
  it('brings back a removed box with its wires, and saves it', async () => {
    await setup()
    const s = useWorkflow.getState()
    expect(s.canUndo).toBe(false)
    const n1 = s.addNode('num', { x: 0, y: 0 })
    s.connect({ source: n1, source_port: 'n', target: 'goal', target_port: 'result' })
    s.removeNode(n1)
    expect(useWorkflow.getState().canUndo).toBe(true)
    useWorkflow.getState().undo()
    const wf = useWorkflow.getState().workflow!
    expect(wf.nodes.map((n) => n.id)).toEqual(['goal', n1])
    expect(wf.edges).toHaveLength(1)
    expect(useWorkflow.getState().dirty).toBe(true)
    // two more steps back: the wire, then the box itself; then nothing is left to undo
    useWorkflow.getState().undo()
    expect(useWorkflow.getState().workflow!.edges).toHaveLength(0)
    useWorkflow.getState().undo()
    expect(useWorkflow.getState().workflow!.nodes.map((n) => n.id)).toEqual(['goal'])
    expect(useWorkflow.getState().canUndo).toBe(false)
    useWorkflow.getState().undo() // a no-op
    expect(useWorkflow.getState().workflow!.nodes.map((n) => n.id)).toEqual(['goal'])
  })

  it('a restored box gets its ports back', async () => {
    await setup()
    const s = useWorkflow.getState()
    const n1 = s.addNode('num', { x: 0, y: 0 })
    await flush()
    s.removeNode(n1)
    expect(useWorkflow.getState().portsByNode[n1]).toBeUndefined()
    useWorkflow.getState().undo()
    await flush()
    expect(useWorkflow.getState().portsByNode[n1]).toEqual(staticPorts('num'))
  })

  it('typing into one box is one step, not one per key', async () => {
    await setup()
    const s = useWorkflow.getState()
    const n1 = s.addNode('num', { x: 0, y: 0 })
    s.updateConfig(n1, { k: 4 })
    s.updateConfig(n1, { k: 45 })
    s.updateConfig(n1, { k: 456 })
    useWorkflow.getState().undo()
    expect(useWorkflow.getState().workflow!.nodes.find((n) => n.id === n1)!.config.k).toBe(3)
  })

  it('a change made by someone else clears what can be undone', async () => {
    await setup()
    useWorkflow.getState().moveNode('goal', { x: 5, y: 5 })
    await useWorkflow.getState().save()
    const other = { ...useWorkflow.getState().workflow!, name: 'Other', revision: 9 }
    useWorkflow.getState().applyRemote({ type: 'workflow_changed', revision: 9, by: 'operator', workflow: other })
    expect(useWorkflow.getState().canUndo).toBe(false)
  })

  it('opening a workflow starts with nothing to undo', async () => {
    await setup()
    useWorkflow.getState().moveNode('goal', { x: 5, y: 5 })
    await setup()
    expect(useWorkflow.getState().canUndo).toBe(false)
  })
})
