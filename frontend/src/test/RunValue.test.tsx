import { ReactFlowProvider } from '@xyflow/react'
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import BaseNode from '../components/nodes/BaseNode'
import { RunValueCard } from '../components/nodes/RunValue'
import { initialRunData, useRun, type NodeRunState } from '../store/run'
import type { NodeTypeInfo, WfNode } from '../types'

const ran = (over: Partial<NodeRunState> = {}): NodeRunState => ({ status: 'done', iteration: 1, chunks: '', ...over })
const set = (node: NodeRunState, outputs?: Record<string, unknown>, iteration = node.iteration) =>
  useRun.setState({ nodes: { n1: node }, outputs: outputs ? { n1: { [iteration]: outputs } } : {} })

beforeEach(() => useRun.setState(initialRunData()))
afterEach(cleanup)

describe('run value card', () => {
  it('shows nothing for a node that has not run', () => {
    const { container } = render(<RunValueCard nodeId="n1" />)
    expect(container).toBeEmptyDOMElement()
  })

  it('shows every output port by name, text as plain text', () => {
    set(ran(), { answer: 'first line\nsecond line', count: 3, ok: true })
    render(<RunValueCard nodeId="n1" />)
    expect([...document.querySelectorAll('.out-port-name')].map((e) => e.textContent)).toEqual(['answer', 'count', 'ok'])
    const text = document.querySelector('.rv-text')!
    expect(text.textContent).toBe('first line\nsecond line')
    expect([...document.querySelectorAll('.rv-plain')].map((e) => e.textContent)).toEqual(['3', 'true'])
  })

  it('shows an object as indented JSON with keys, strings, numbers and words marked', () => {
    const value = { name: 'a "quoted" one', n: -1.5, on: false, none: null, list: [1, 'two'] }
    set(ran(), { result: value })
    render(<RunValueCard nodeId="n1" />)
    const pre = document.querySelector('.rv-json')!
    expect(pre.textContent).toBe(JSON.stringify(value, null, 2))
    const marked = (kind: string) => [...pre.querySelectorAll(`.rv-${kind}`)].map((e) => e.textContent)
    expect(marked('key')).toEqual(['"name"', '"n"', '"on"', '"none"', '"list"'])
    expect(marked('str')).toEqual(['"a \\"quoted\\" one"', '"two"'])
    expect(marked('num')).toEqual(['-1.5', '1'])
    expect(marked('word')).toEqual(['false', 'null'])
  })

  it('shows the outputs of the iteration the node is on', () => {
    useRun.setState({ nodes: { n1: ran({ iteration: 2 }) }, outputs: { n1: { 1: { text: 'old' }, 2: { text: 'new' } } } })
    render(<RunValueCard nodeId="n1" />)
    expect(screen.getByText('new')).toBeInTheDocument()
    expect(screen.queryByText('old')).toBeNull()
  })

  it('shows the whole text of a running node as it streams', () => {
    set(ran({ status: 'running', chunks: 'so far' }))
    render(<RunValueCard nodeId="n1" />)
    expect(document.querySelector('.rv-text')!.textContent).toBe('so far')
  })

  it('shows the error of a failed node', () => {
    set(ran({ status: 'failed', error: 'boom' }))
    render(<RunValueCard nodeId="n1" />)
    expect(document.querySelector('.rv-error')!.textContent).toBe('boom')
  })

  it('a stored value keeps its preview and its load button', () => {
    set(ran(), { big: { $blob: 'abc', preview: 'start of it', size: 4096 } })
    render(<RunValueCard nodeId="n1" />)
    expect(screen.getByText(/start of it/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'load' })).toBeInTheDocument()
  })
})

describe('a box on the canvas', () => {
  it('no longer prints the value of its last run inside itself', () => {
    const info: NodeTypeInfo = { name: 'text', family: 'context', title: 'Text', description: '', inputs: [], outputs: [], config_schema: {}, ui: {} }
    const node: WfNode = { id: 'n1', type: 'text', title: 'Note', position: { x: 0, y: 0 }, config: {} }
    set(ran({ preview: '{"ugly":"json"}' }), { text: { ugly: 'json' } })
    const { container } = render(
      <ReactFlowProvider>
        <BaseNode {...({ id: 'n1', data: { node, info, ports: { inputs: [], outputs: [] } }, selected: false } as unknown as Parameters<typeof BaseNode>[0])} />
      </ReactFlowProvider>,
    )
    expect(screen.getByText('Note')).toBeInTheDocument()
    expect(container.textContent).not.toContain('ugly')
    expect(container.querySelector('.hnode-preview')).toBeNull()
  })
})
