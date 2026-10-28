import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { createLibraryVersion: vi.fn(), library: vi.fn(), nodes: vi.fn(), ports: vi.fn() } }
})
vi.mock('../components/CodeEditor', () => ({
  default: ({ value, readOnly }: { value: string; readOnly?: boolean }) => (
    <pre data-testid="code" data-readonly={String(!!readOnly)}>{value}</pre>
  ),
}))

import { ApiError, api } from '../api/client'
import SaveToLibrary from '../components/SaveToLibrary'
import { useWorkflow } from '../store/workflow'
import type { NodeTypeInfo, WfNode } from '../types'

const NODE: WfNode = {
  id: 'py1', type: 'python_code', title: 'Make Loud', position: { x: 5, y: 6 },
  config: { code: "result = inputs['text'].upper()", inputs: ['text', 'n'], outputs: ['result'], timeout_s: 300, effect: 'write' },
}
const NEW_TYPE: NodeTypeInfo = {
  name: 'lib:make-loud@1', family: 'library', title: 'Make Loud', description: '',
  inputs: [{ name: 'text', type: 'any', required: true, many: false }], outputs: [], config_schema: { type: 'object', properties: {} },
  ui: {}, library: { name: 'make-loud', version: 1, effect: 'write', secrets: [], packages: [] },
}

beforeEach(() => {
  for (const f of Object.values(api)) vi.mocked(f).mockReset()
  vi.mocked(api.library).mockResolvedValue([])
  vi.mocked(api.ports).mockResolvedValue({ inputs: [], outputs: [] })
  vi.mocked(api.createLibraryVersion).mockResolvedValue({ spec: {} as never, version: 1 })
  // After a save the registry is reloaded and carries the new type.
  vi.mocked(api.nodes).mockResolvedValue([NEW_TYPE])
  useWorkflow.setState({
    registry: [],
    workflow: {
      version: 1, name: 'W', slug: 'w', revision: 0, nodes: [NODE], edges: [],
      settings: { concurrency: 4, max_iterations_per_node: 20 },
    },
  })
})
afterEach(cleanup)

const type = (label: string, text: string) => userEvent.type(screen.getByLabelText(label), text)

describe('SaveToLibrary', () => {
  it('prefills the form from the node', () => {
    render(<SaveToLibrary node={NODE} onClose={() => {}} />)
    expect(screen.getByLabelText('Name')).toHaveValue('make-loud')
    expect(screen.getByLabelText('Title')).toHaveValue('Make Loud')
    expect(screen.getByLabelText('Effect')).toHaveValue('write')
    expect(screen.getByLabelText('Input text')).toHaveValue('')
    expect(screen.getByLabelText('Input n')).toHaveValue('')
  })

  it('posts the spec and retypes the node to the new lib: type', async () => {
    const onClose = vi.fn()
    render(<SaveToLibrary node={NODE} onClose={onClose} />)
    await type('Description', 'Shouts')
    await type('Input text', 'what to shout')
    await type('Input n', 'how often')
    await type('Secrets', 'TOKEN, KEY')
    await type('Packages', 'requests==2.32.3')
    await userEvent.click(screen.getByRole('button', { name: 'Save to library' }))
    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(api.createLibraryVersion).toHaveBeenCalledWith({
      name: 'make-loud', title: 'Make Loud', description: 'Shouts',
      inputs: [
        { name: 'text', type: 'any', description: 'what to shout' },
        { name: 'n', type: 'any', description: 'how often' },
      ],
      outputs: [{ name: 'result', type: 'any' }],
      config_schema: { type: 'object', properties: {} },
      secrets: ['TOKEN', 'KEY'], packages: ['requests==2.32.3'], effect: 'write',
      code: "result = inputs['text'].upper()",
    })
    const n = useWorkflow.getState().workflow!.nodes[0]
    expect(n).toMatchObject({ id: 'py1', type: 'lib:make-loud@1', position: { x: 5, y: 6 }, config: {} })
  })

  it('is busy while the installer runs and shows its output when the install fails', async () => {
    let fail!: (e: unknown) => void
    vi.mocked(api.createLibraryVersion).mockReturnValue(new Promise((_, rej) => (fail = rej)))
    render(<SaveToLibrary node={NODE} onClose={() => {}} />)
    await type('Description', 'd')
    await type('Input text', 'x')
    await type('Input n', 'y')
    await userEvent.click(screen.getByRole('button', { name: 'Save to library' }))
    expect(screen.getByRole('button', { name: 'Installing…' })).toBeDisabled()
    fail(new ApiError(422, 'pip: no matching distribution'))
    expect(await screen.findByText('pip: no matching distribution')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Save to library' })).toBeEnabled()
    expect(useWorkflow.getState().workflow!.nodes[0].type).toBe('python_code')
  })

  it('shows the messages of a pydantic 422', async () => {
    vi.mocked(api.createLibraryVersion).mockRejectedValue(
      new ApiError(422, [{ msg: 'Value error, name must be a slug' }, { msg: 'Value error, bad pin' }]),
    )
    render(<SaveToLibrary node={NODE} onClose={() => {}} />)
    await type('Description', 'd')
    await type('Input text', 'x')
    await type('Input n', 'y')
    await userEvent.click(screen.getByRole('button', { name: 'Save to library' }))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Value error, name must be a slug')
    expect(alert).toHaveTextContent('Value error, bad pin')
  })

  it('keeps the wires whose ports the library node has', async () => {
    const wf = useWorkflow.getState().workflow!
    const other = { ...NODE, id: 'src', type: 'text', config: {} }
    const edge = (id: string, source: string, sp: string, target: string, tp: string) => ({
      id, source, source_port: sp, target, target_port: tp, kind: 'data' as const, back: false,
    })
    useWorkflow.setState({
      workflow: {
        ...wf,
        nodes: [NODE, other],
        edges: [edge('keep', 'src', 'text', 'py1', 'text'), edge('drop', 'src', 'text', 'py1', 'n')],
      },
    })
    render(<SaveToLibrary node={NODE} onClose={() => {}} />)
    await type('Description', 'd')
    await type('Input text', 'x')
    await type('Input n', 'y')
    await userEvent.click(screen.getByRole('button', { name: 'Save to library' }))
    await waitFor(() => expect(useWorkflow.getState().workflow!.nodes[0].type).toBe('lib:make-loud@1'))
    expect(useWorkflow.getState().workflow!.edges.map((e) => e.id)).toEqual(['keep'])
  })

  it('does not post without a description for the node and each input', async () => {
    render(<SaveToLibrary node={NODE} onClose={() => {}} />)
    expect(screen.getByRole('button', { name: 'Save to library' })).toBeDisabled()
  })
})

describe('Save to library and unapproved code', () => {
  it('shows the code it publishes, read-only', () => {
    render(<SaveToLibrary node={NODE} onClose={() => {}} />)
    const code = within(screen.getByRole('group', { name: 'Code' })).getByTestId('code')
    expect(code).toHaveTextContent("result = inputs['text'].upper()")
    expect(code).toHaveAttribute('data-readonly', 'true')
  })

  it('is disabled with a note while the node card says code waits for approval', async () => {
    const { default: Inspector } = await import('../components/Inspector')
    const PY: NodeTypeInfo = { ...NEW_TYPE, name: 'python_code', family: 'code', library: null }
    useWorkflow.setState({
      registry: [PY],
      selectedId: 'py1',
      issues: [{ level: 'warning', node_id: 'py1', edge_id: null, message: "code waits for the owner's approval: propose it" }],
    })
    render(<Inspector />)
    expect(screen.getByRole('button', { name: 'Save to library…' })).toBeDisabled()
    expect(screen.getByText('Code waits for approval: approve its proposal first')).toBeInTheDocument()
    useWorkflow.setState({ issues: [] })
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save to library…' })).toBeEnabled())
  })
})
