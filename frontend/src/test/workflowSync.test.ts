import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { NodeTypeInfo, PortInfo, WfNode, Workflow, WorkflowChanged } from '../types'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: { nodes: vi.fn(), ports: vi.fn(), workflow: vi.fn(), saveWorkflow: vi.fn(), workflowWaiting: vi.fn() },
  }
})
vi.mock('../api/ws', () => ({ connectWorkflow: vi.fn(() => ({ close: vi.fn() })) }))

import { ApiError, api } from '../api/client'
import { connectWorkflow, type CloseReason } from '../api/ws'
import { useToasts } from '../store/toasts'
import { useWorkflow } from '../store/workflow'

const port = (name: string, type: string, required = true, many = false): PortInfo => ({
  name, type, required, many,
})

const REGISTRY: NodeTypeInfo[] = [
  {
    name: 'goal', family: 'goal', title: 'Goal', description: '',
    inputs: [port('result', 'any', false)], outputs: [port('goal', 'json')],
    config_schema: { properties: {} }, ui: { color: '#fff' },
  },
  {
    name: 'text', family: 'context', title: 'Text', description: '',
    inputs: [], outputs: [port('text', 'text')],
    config_schema: { properties: { text: { type: 'string', default: 'hello' } } },
    ui: { color: '#fff' },
  },
  {
    name: 'llm', family: 'llm', title: 'LLM call', description: '',
    inputs: [port('prompt', 'text', false)], outputs: [port('text', 'text')],
    config_schema: { properties: {} }, ui: { color: '#fff' },
  },
]

const mocked = vi.mocked(api)

const textNode = (id: string, text = 'hi'): WfNode => ({
  id, type: 'text', title: '', position: { x: 0, y: 0 }, config: { text },
})

function base(): Workflow {
  return {
    version: 1, name: 'W', slug: 'w',
    nodes: [
      { id: 'goal', type: 'goal', title: '', position: { x: 0, y: 0 }, config: {} },
      textNode('t1'),
    ],
    edges: [],
    settings: { concurrency: 4, max_iterations_per_node: 20 }, revision: 3,
  }
}

const withRemoteNode = (wf: Workflow, revision: number): Workflow => ({
  ...structuredClone(wf),
  revision,
  nodes: [
    ...structuredClone(wf.nodes),
    { id: 'summarise', type: 'llm', title: 'summarise', position: { x: 5, y: 5 }, config: {} },
  ],
})

function onChange(): (m: WorkflowChanged) => void {
  const calls = vi.mocked(connectWorkflow).mock.calls
  return calls[calls.length - 1][1]
}

async function setup() {
  mocked.nodes.mockResolvedValue(REGISTRY)
  mocked.workflow.mockResolvedValue({ workflow: base(), issues: [] })
  await useWorkflow.getState().loadRegistry()
  await useWorkflow.getState().open('w')
}

const flush = () => new Promise<void>((r) => setTimeout(r, 0))
const toastTexts = () => useToasts.getState().items.map((t) => t.text)

beforeEach(() => {
  vi.mocked(connectWorkflow).mockClear()
  useWorkflow.setState(useWorkflow.getInitialState(), true)
  useToasts.setState(useToasts.getInitialState(), true)
  mocked.ports.mockImplementation(async (type) => {
    const t = REGISTRY.find((r) => r.name === type)!
    return { inputs: t.inputs, outputs: t.outputs }
  })
  mocked.workflowWaiting.mockResolvedValue({ nodes: [] })
  // A real server bumps the revision on every successful save.
  mocked.saveWorkflow.mockImplementation(async (wf) => ({
    workflow: { ...structuredClone(wf), revision: wf.revision + 1 }, issues: [],
  }))
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('revision-aware saves', () => {
  it('open() subscribes to the workflow and mirrors its revision', async () => {
    await setup()
    expect(connectWorkflow).toHaveBeenCalledWith('w', expect.any(Function), expect.any(Function), expect.any(Function))
    expect(useWorkflow.getState().revision).toBe(3)
  })

  it('a successful save adopts the server revision', async () => {
    await setup()
    useWorkflow.getState().updateConfig('t1', { text: 'mine' })
    await useWorkflow.getState().save()
    expect(mocked.saveWorkflow.mock.calls[0][0].revision).toBe(3)
    expect(useWorkflow.getState().revision).toBe(4)
    expect(useWorkflow.getState().workflow!.revision).toBe(4)
    expect(useWorkflow.getState().dirty).toBe(false)
  })

  it('on 409 merges the local edit with the remote node and saves again on the server revision', async () => {
    await setup()
    const remote = withRemoteNode(base(), 7)
    mocked.saveWorkflow.mockRejectedValueOnce(new ApiError(409, { revision: 7, workflow: remote }))
    useWorkflow.getState().updateConfig('t1', { text: 'mine' })
    await useWorkflow.getState().save()

    const wf = useWorkflow.getState().workflow!
    expect(wf.nodes.find((n) => n.id === 't1')!.config).toEqual({ text: 'mine' })
    expect(wf.nodes.some((n) => n.id === 'summarise')).toBe(true)
    expect(mocked.saveWorkflow).toHaveBeenCalledTimes(2)
    const retry = mocked.saveWorkflow.mock.calls[1][0]
    expect(retry.revision).toBe(7)
    expect(retry.nodes.find((n) => n.id === 't1')!.config).toEqual({ text: 'mine' })
    expect(retry.nodes.some((n) => n.id === 'summarise')).toBe(true)
    expect(useWorkflow.getState().revision).toBe(8)
    expect(useWorkflow.getState().dirty).toBe(false)
  })

  it('a second 409 leaves the graph dirty and says so', async () => {
    await setup()
    mocked.saveWorkflow
      .mockRejectedValueOnce(new ApiError(409, { revision: 7, workflow: withRemoteNode(base(), 7) }))
      .mockRejectedValueOnce(new ApiError(409, { revision: 8, workflow: withRemoteNode(base(), 8) }))
    useWorkflow.getState().updateConfig('t1', { text: 'mine' })
    await useWorkflow.getState().save()
    expect(mocked.saveWorkflow).toHaveBeenCalledTimes(2)
    expect(useWorkflow.getState().dirty).toBe(true)
    expect(useWorkflow.getState().workflow!.nodes.find((n) => n.id === 't1')!.config).toEqual({ text: 'mine' })
    expect(toastTexts()).toContain('Could not save: the graph changed again')
  })

  it('after a second 409 schedules another save, so the merged edit reaches the server', async () => {
    await setup()
    vi.useFakeTimers()
    try {
      mocked.saveWorkflow
        .mockRejectedValueOnce(new ApiError(409, { revision: 7, workflow: withRemoteNode(base(), 7) }))
        .mockRejectedValueOnce(new ApiError(409, { revision: 8, workflow: withRemoteNode(base(), 8) }))
      useWorkflow.getState().updateConfig('t1', { text: 'mine' })
      await useWorkflow.getState().save()
      expect(mocked.saveWorkflow).toHaveBeenCalledTimes(2)
      expect(toastTexts()).toContain('Could not save: the graph changed again')
      await vi.advanceTimersByTimeAsync(5000)
      expect(mocked.saveWorkflow).toHaveBeenCalledTimes(3)
      const retry = mocked.saveWorkflow.mock.calls[2][0]
      expect(retry.revision).toBe(8)
      expect(retry.nodes.find((n) => n.id === 't1')!.config).toEqual({ text: 'mine' })
      expect(retry.nodes.some((n) => n.id === 'summarise')).toBe(true)
      expect(useWorkflow.getState().dirty).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })
  it('ignores a 409 body older than a change that already arrived, and retries on the current revision', async () => {
    await setup()
    let reject!: () => void
    mocked.saveWorkflow.mockImplementationOnce(
      () => new Promise((_, rej) => { reject = () => rej(new ApiError(409, { revision: 4, workflow: withRemoteNode(base(), 4) })) }),
    )
    useWorkflow.getState().updateConfig('t1', { text: 'mine' })
    const saving = useWorkflow.getState().save()
    await flush()
    const r4 = withRemoteNode(base(), 4)
    onChange()({ type: 'workflow_changed', revision: 4, by: 'operator', workflow: r4 })
    const r5 = { ...structuredClone(r4), revision: 5, nodes: [...structuredClone(r4.nodes), textNode('x9')] }
    onChange()({ type: 'workflow_changed', revision: 5, by: 'operator', workflow: r5 })
    reject()
    await saving
    expect(mocked.saveWorkflow).toHaveBeenCalledTimes(2)
    const retry = mocked.saveWorkflow.mock.calls[1][0]
    expect(retry.revision).toBe(5)
    expect(retry.nodes.map((n) => n.id).sort()).toEqual(['goal', 'summarise', 't1', 'x9'])
    expect(retry.nodes.find((n) => n.id === 't1')!.config).toEqual({ text: 'mine' })
    expect(useWorkflow.getState().revision).toBe(6)
  })

  it('concurrent opens keep only the latest socket', async () => {
    mocked.nodes.mockResolvedValue(REGISTRY)
    mocked.workflow.mockResolvedValue({ workflow: base(), issues: [] })
    await useWorkflow.getState().loadRegistry()
    await Promise.all([useWorkflow.getState().open('w'), useWorkflow.getState().open('w')])
    const results = vi.mocked(connectWorkflow).mock.results.map((r) => r.value as { close: () => void })
    expect(results).toHaveLength(2)
    expect(results[0].close).toHaveBeenCalled()
    expect(results[1].close).not.toHaveBeenCalled()
  })
})

describe('remote changes', () => {
  it('applies a newer operator change and toasts what was added', async () => {
    await setup()
    useWorkflow.getState().select('t1')
    onChange()({ type: 'workflow_changed', revision: 4, by: 'operator', workflow: withRemoteNode(base(), 4) })
    const s = useWorkflow.getState()
    expect(s.revision).toBe(4)
    expect(s.workflow!.nodes.some((n) => n.id === 'summarise')).toBe(true)
    expect(s.selectedId).toBe('t1')
    expect(s.dirty).toBe(false)
    expect(toastTexts()).toEqual(['operator added LLM call "summarise"'])
  })

  it('keeps an unsaved local edit when a remote change lands', async () => {
    await setup()
    useWorkflow.getState().updateConfig('t1', { text: 'mine' })
    onChange()({ type: 'workflow_changed', revision: 4, by: 'operator', workflow: withRemoteNode(base(), 4) })
    const wf = useWorkflow.getState().workflow!
    expect(wf.nodes.find((n) => n.id === 't1')!.config).toEqual({ text: 'mine' })
    expect(wf.nodes.some((n) => n.id === 'summarise')).toBe(true)
    expect(useWorkflow.getState().dirty).toBe(true)
    await useWorkflow.getState().save()
    expect(mocked.saveWorkflow.mock.calls[0][0].revision).toBe(4)
  })

  it('ignores a message with a revision it already has', async () => {
    await setup()
    onChange()({ type: 'workflow_changed', revision: 3, by: 'operator', workflow: withRemoteNode(base(), 3) })
    expect(useWorkflow.getState().workflow!.nodes.some((n) => n.id === 'summarise')).toBe(false)
    expect(toastTexts()).toEqual([])
  })

  it('clears the selection when the remote removed the selected node', async () => {
    await setup()
    useWorkflow.getState().select('t1')
    const remote = { ...base(), revision: 4, nodes: base().nodes.filter((n) => n.id !== 't1') }
    onChange()({ type: 'workflow_changed', revision: 4, by: 'operator', workflow: remote })
    expect(useWorkflow.getState().selectedId).toBeNull()
    expect(toastTexts()).toEqual(['operator removed node "t1"'])
  })

  it('refreshes ports for a node whose config the remote changed', async () => {
    await setup()
    mocked.ports.mockClear()
    const remote = { ...base(), revision: 4, nodes: [base().nodes[0], textNode('t1', 'theirs')] }
    onChange()({ type: 'workflow_changed', revision: 4, by: 'operator', workflow: remote })
    await flush()
    expect(mocked.ports).toHaveBeenCalledTimes(1)
    expect(mocked.ports).toHaveBeenCalledWith('text', { text: 'theirs' })
    expect(toastTexts()).toEqual(['operator changed node "t1"'])
  })

  it('names connections and summarises big changes', async () => {
    await setup()
    const e = {
      id: 't1:text->goal:result', source: 't1', source_port: 'text', target: 'goal',
      target_port: 'result', kind: 'data' as const, back: false,
    }
    onChange()({ type: 'workflow_changed', revision: 4, by: 'operator', workflow: { ...base(), revision: 4, edges: [e] } })
    expect(toastTexts()).toEqual(['operator connected t1 → goal'])
    const many = {
      ...base(), revision: 5,
      nodes: [...base().nodes, textNode('x1'), textNode('x2'), textNode('x3'), textNode('x4')],
    }
    onChange()({ type: 'workflow_changed', revision: 5, by: 'operator', workflow: many })
    expect(toastTexts()).toEqual(['operator connected t1 → goal', 'operator changed the graph'])
  })

  it('does not toast our own save echoed by the server', async () => {
    await setup()
    useWorkflow.getState().updateConfig('t1', { text: 'mine' })
    await useWorkflow.getState().save()
    const sent = mocked.saveWorkflow.mock.calls[0][0]
    onChange()({ type: 'workflow_changed', revision: 4, by: 'owner', workflow: { ...sent, revision: 4 } })
    expect(toastTexts()).toEqual([])
    expect(useWorkflow.getState().revision).toBe(4)
  })

  it('does not toast our own save when the echo beats the PUT response', async () => {
    await setup()
    let respond!: () => void
    mocked.saveWorkflow.mockImplementationOnce(
      (wf) =>
        new Promise((resolve) => {
          respond = () => resolve({ workflow: { ...structuredClone(wf), revision: wf.revision + 1 }, issues: [] })
        }),
    )
    useWorkflow.getState().updateConfig('t1', { text: 'mine' })
    const saving = useWorkflow.getState().save()
    await flush()
    const sent = mocked.saveWorkflow.mock.calls[0][0]
    onChange()({ type: 'workflow_changed', revision: 4, by: 'owner', workflow: { ...structuredClone(sent), revision: 4 } })
    respond()
    await saving
    expect(toastTexts()).toEqual([])
    expect(useWorkflow.getState().revision).toBe(4)
    expect(useWorkflow.getState().dirty).toBe(false)
  })

  it('does not go back to an older revision when a PUT response arrives late', async () => {
    await setup()
    let respond!: () => void
    mocked.saveWorkflow.mockImplementationOnce(
      (wf) =>
        new Promise((resolve) => {
          respond = () => resolve({ workflow: { ...structuredClone(wf), revision: wf.revision + 1 }, issues: [] })
        }),
    )
    useWorkflow.getState().updateConfig('t1', { text: 'mine' })
    const saving = useWorkflow.getState().save()
    await flush()
    const sent = mocked.saveWorkflow.mock.calls[0][0]
    onChange()({ type: 'workflow_changed', revision: 4, by: 'owner', workflow: { ...structuredClone(sent), revision: 4 } })
    onChange()({ type: 'workflow_changed', revision: 5, by: 'operator', workflow: withRemoteNode({ ...sent }, 5) })
    respond()
    await saving
    expect(useWorkflow.getState().revision).toBe(5)
    expect(useWorkflow.getState().workflow!.nodes.some((n) => n.id === 'summarise')).toBe(true)
  })

  it('tells the owner when live sync gave up', async () => {
    await setup()
    const calls = vi.mocked(connectWorkflow).mock.calls
    const onClose = calls[calls.length - 1][2] as (r: CloseReason) => void
    onClose('gave_up')
    expect(toastTexts()).toEqual(['Lost live sync with the graph; reload to resync'])
  })
})

const WAITS = (node_id: string) => ({
  level: 'warning' as const, node_id, edge_id: null, message: "code waits for the owner's approval: propose it",
})

describe('code waits notice and registry follow live changes', () => {
  it('a remote change brings the notice of code that waits', async () => {
    await setup()
    mocked.workflowWaiting.mockResolvedValue({ nodes: ['t1'] })
    onChange()({ type: 'workflow_changed', revision: 4, by: 'operator', workflow: { ...base(), revision: 4 } })
    await vi.waitFor(() => expect(useWorkflow.getState().issues).toContainEqual(WAITS('t1')))
    expect(mocked.workflowWaiting).toHaveBeenCalledWith('w')
  })

  it('refreshWaiting drops the notice once the code is approved, keeping other issues', async () => {
    await setup()
    const other = { level: 'warning' as const, node_id: 't1', edge_id: null, message: 'something else' }
    useWorkflow.setState({ issues: [WAITS('t1'), other] })
    mocked.workflowWaiting.mockResolvedValue({ nodes: [] })
    await useWorkflow.getState().refreshWaiting()
    expect(useWorkflow.getState().issues).toEqual([other])
  })

  it('a remote document with a type the registry does not know reloads the registry', async () => {
    await setup()
    mocked.nodes.mockClear()
    const wf = { ...base(), revision: 4 }
    wf.nodes = [...wf.nodes, { id: 'lib', type: 'lib:web-search@1', title: '', position: { x: 0, y: 0 }, config: {} }]
    onChange()({ type: 'workflow_changed', revision: 4, by: 'operator', workflow: wf })
    await vi.waitFor(() => expect(mocked.nodes).toHaveBeenCalled())
  })
})

describe('toasts', () => {
  it('removes a toast after 4000 ms and on dismiss', () => {
    vi.useFakeTimers()
    try {
      useToasts.getState().push('a')
      useToasts.getState().push('b')
      expect(toastTexts()).toEqual(['a', 'b'])
      useToasts.getState().dismiss(useToasts.getState().items[0].id)
      expect(toastTexts()).toEqual(['b'])
      vi.advanceTimersByTime(4000)
      expect(toastTexts()).toEqual([])
    } finally {
      vi.useRealTimers()
    }
  })
})
