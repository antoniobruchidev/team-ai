import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: {
      secrets: vi.fn(), library: vi.fn(), nodeLastRun: vi.fn(), nodeHistory: vi.fn(),
      agentProfiles: vi.fn(), box: vi.fn(), operator: vi.fn(),
    }, }
})

import { api } from '../api/client'
import Inspector from '../components/Inspector'
import { useWorkflow } from '../store/workflow'
import type { NodeTypeInfo, WfNode } from '../types'

const GROUP: NodeTypeInfo = {
  name: 'group', family: 'box', title: 'Group', description: '', inputs: [], outputs: [],
  config_schema: { type: 'object', properties: { nodes: { type: 'array' }, edges: { type: 'array' } } },
  ui: {}, library: null,
}

const MASTER: NodeTypeInfo = {
  name: 'lib:loud@2', family: 'library', title: 'Loud', description: '',
  inputs: [{ name: 'text', type: 'text', required: true, many: false }],
  outputs: [{ name: 'out', type: 'text', required: true, many: false }],
  config_schema: { type: 'object', properties: {} }, ui: {},
  library: {
    name: 'loud', version: 2, registry_name: 'boxes[loud][v2]', master: true, inside: 3, secrets: [], packages: [],
  } as never,
}

const inner = {
  nodes: [
    { id: 'a', type: 'text', title: '', position: { x: 0, y: 0 }, config: { text: 'hi' } },
    { id: 'b', type: 'condition', title: '', position: { x: 0, y: 0 }, config: {} },
  ],
  edges: [],
  inputs: [{ name: 'in', type: 'text', targets: [['b', 'value']] }],
  outputs: [{ name: 'done', type: 'any', node: 'b', port: 'true' }],
}

const select = (node: WfNode, info: NodeTypeInfo, ports?: { inputs: unknown[]; outputs: unknown[] }) => {
  const openBox = vi.fn().mockResolvedValue(undefined)
  useWorkflow.setState({
    registry: [info],
    selectedId: node.id,
    openPath: [],
    portsByNode: ports ? { [node.id]: ports } : {},
    workflow: { slug: 'w', nodes: [node], edges: [] } as never,
    openBox,
  } as never)
  return openBox
}

beforeEach(() => {
  vi.mocked(api.secrets).mockReset().mockResolvedValue({ secrets: [] } as never)
  vi.mocked(api.library).mockReset().mockResolvedValue([])
  vi.mocked(api.agentProfiles).mockReset().mockResolvedValue([])
  vi.mocked(api.box).mockReset().mockRejectedValue(new Error('offline'))
  vi.mocked(api.operator).mockReset().mockResolvedValue({ agent: 'claude_code' } as never)
})
afterEach(cleanup)

describe('Inspector for a box', () => {
  it('shows a group read-only: not published, how many inside, its ports and Open', async () => {
    const node = { id: 'g1', type: 'group', title: 'Checks', position: { x: 0, y: 0 }, config: inner } as WfNode
    const openBox = select(node, GROUP, {
      inputs: [{ name: 'in', type: 'text', required: true }],
      outputs: [{ name: 'done', type: 'any', required: true }],
    })
    render(<Inspector />)
    const summary = screen.getByLabelText('Box summary')
    expect(summary).toHaveTextContent('Checks')
    expect(summary).toHaveTextContent('not published')
    expect(summary).toHaveTextContent('2 inside')
    expect(summary).toHaveTextContent('Inputs: in (text)')
    expect(summary).toHaveTextContent('Outputs: done (any)')
    // The inside is for looking only: no form edits the inner graph.
    expect(screen.queryByRole('textbox', { name: /nodes|edges/i })).toBeNull()
    // Only the box's own Agent fields are editable, none of its inside.
    const fields = [...document.querySelectorAll('.insp-body textarea, .insp-body input, .insp-body select')]
    expect(fields.every((f) => f.closest('[aria-label="Agent"]'))).toBe(true)
    await userEvent.click(screen.getByRole('button', { name: 'Open' }))
    expect(openBox).toHaveBeenCalledWith('g1')
  })

  it('shows a master node by its registry name, and keeps its title and notes editable', async () => {
    const node = { id: 'm', type: 'lib:loud@2', title: '', position: { x: 0, y: 0 }, config: {} } as WfNode
    select(node, MASTER)
    render(<Inspector />)
    const summary = screen.getByLabelText('Box summary')
    expect(summary).toHaveTextContent('Loud')
    expect(summary).toHaveTextContent('boxes[loud][v2]')
    expect(summary).toHaveTextContent('3 inside')
    expect(summary).toHaveTextContent('Inputs: text (text)')
    expect(summary).toHaveTextContent('Outputs: out (text)')
    expect(screen.getByLabelText('Node title')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('tab', { name: 'Notes' }))
    expect(screen.getByLabelText('Notes')).toBeInTheDocument()
  })
})
