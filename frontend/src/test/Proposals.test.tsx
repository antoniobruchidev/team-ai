import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: {
      proposals: vi.fn(),
      proposal: vi.fn(),
      approveProposal: vi.fn(),
      rejectProposal: vi.fn(),
      libraryVersion: vi.fn(),
      nodes: vi.fn(),
      workflowWaiting: vi.fn(),
      workflowLimits: vi.fn(),
      services: vi.fn(),
      waitingTests: vi.fn(),
      approveTest: vi.fn(),
      rejectTest: vi.fn(),
      models: vi.fn(),
    },
    deployOpsApi: {
      preview: vi.fn(),
      approve: vi.fn(),
      size: vi.fn(),
    },
  }
})
vi.mock('../components/CodeEditor', () => ({
  default: ({ value, readOnly }: { value: string; readOnly?: boolean }) => (
    <pre data-testid="code" data-readonly={String(!!readOnly)}>{value}</pre>
  ),
}))

import { ApiError, api, deployOpsApi } from '../api/client'
import { lineDiff } from '../components/lineDiff'
import Proposals from '../components/Proposals'
import { useApprovals } from '../store/approvals'
import { useWorkflow } from '../store/workflow'
import { useServices } from '../store/services'
import type { Proposal, TestRecord } from '../types'

const CASE = { why: 'because '.repeat(30), reach: 'api.example.com', effect: 'read' as const }
const SPEC = {
  name: 'shout', title: 'Shout', description: 'd', effect: 'read' as const,
  secrets: ['TOK'], packages: ['requests==2.32.3'], code: 'a\nb2\nc',
}

const code = (id: number, patch: Partial<Proposal> = {}): Proposal => ({
  id, workflow_slug: 'wf', kind: 'code', body: { case: CASE, node_id: 'py' }, code: ['print(1)'],
  status: 'pending', reason: null, error: null, created: 1, decided_at: null, via: null, ...patch,
})
const node = (id: number, patch: Partial<Proposal> = {}): Proposal => ({
  ...code(id), kind: 'node', body: { case: CASE, spec: SPEC, replaces: null }, code: null, ...patch,
})

function serve(pending: Proposal[], failed: Proposal[] = []) {
  vi.mocked(api.proposals).mockImplementation(async (status) => (status === 'failed' ? failed : pending))
}

beforeEach(() => {
  for (const f of Object.values(api)) vi.mocked(f).mockReset()
  for (const f of Object.values(deployOpsApi)) vi.mocked(f).mockReset()
  useApprovals.setState({ proposals: [], waitingTests: [], error: null })
  useServices.setState({ data: null, error: null })
  vi.mocked(api.waitingTests).mockResolvedValue([])
  vi.mocked(api.services).mockResolvedValue({
    providers: [{ id: 'speechco', title: 'SpeechCo', kind: 'plain', key: 'SPEECH_KEY', source: 'local', key_state: 'set' }],
    services: [],
    errors: [],
  })
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

describe('Proposals badge', () => {
  it('counts pending and failed proposals and polls every 15 s', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    serve([code(1), node(2)], [code(3, { status: 'failed', error: 'pip died' })])
    render(<Proposals />)
    expect(await screen.findByRole('button', { name: 'Proposals 3' })).toBeInTheDocument()
    serve([code(1)])
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15_000)
    })
    expect(await screen.findByRole('button', { name: 'Proposals 1' })).toBeInTheDocument()
  })

  it('approve calls the API and refreshes the count', async () => {
    serve([code(1)])
    vi.mocked(api.proposal).mockResolvedValue(code(1))
    vi.mocked(api.approveProposal).mockImplementation(async () => {
      serve([])
      return code(1, { status: 'approved' })
    })
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /run new code in node py/ }))
    expect(await screen.findByText('api.example.com')).toBeInTheDocument()
    expect(screen.getByTestId('code')).toHaveTextContent('print(1)')
    expect(screen.getByTestId('code')).toHaveAttribute('data-readonly', 'true')
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }))
    expect(api.approveProposal).toHaveBeenCalledWith(1)
    expect(await screen.findByRole('button', { name: 'Proposals 0' })).toBeInTheDocument()
  })

  it('shows a busy state while an approval runs', async () => {
    serve([node(2)])
    vi.mocked(api.proposal).mockResolvedValue(node(2))
    let finish!: (p: Proposal) => void
    vi.mocked(api.approveProposal).mockReturnValue(new Promise((r) => (finish = r)))
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /add node Shout/ }))
    await userEvent.click(await screen.findByRole('button', { name: 'Approve' }))
    expect(screen.getByRole('button', { name: 'Approving…' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Reject' })).toBeDisabled()
    await act(async () => finish(node(2, { status: 'approved' })))
  })

  it('reject sends the reason', async () => {
    serve([code(1)])
    vi.mocked(api.proposal).mockResolvedValue(code(1))
    vi.mocked(api.rejectProposal).mockResolvedValue(code(1, { status: 'rejected' }))
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /run new code/ }))
    await userEvent.type(await screen.findByLabelText('Reason'), 'too broad')
    await userEvent.click(screen.getByRole('button', { name: 'Reject' }))
    expect(api.rejectProposal).toHaveBeenCalledWith(1, 'too broad')
  })

  it('a failed approval keeps the installer error and offers Approve again', async () => {
    serve([], [node(2, { status: 'failed', error: 'no matching distribution' })])
    vi.mocked(api.proposal).mockResolvedValue(node(2, { status: 'failed', error: 'no matching distribution' }))
    vi.mocked(api.approveProposal).mockResolvedValue(node(2, { status: 'failed', error: 'still broken' }))
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /add node Shout/ }))
    expect(await screen.findByRole('alert')).toHaveTextContent('no matching distribution')
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('still broken'))
    expect(screen.getByRole('button', { name: 'Approve' })).toBeEnabled()
  })

  it('a 409 refetches the proposal so the view shows its settled state', async () => {
    serve([code(1)])
    vi.mocked(api.proposal)
      .mockResolvedValueOnce(code(1))
      .mockResolvedValue(code(1, { status: 'approved', via: 'telegram' }))
    vi.mocked(api.approveProposal).mockRejectedValue(new ApiError(409, 'the proposal is already decided'))
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /run new code/ }))
    await userEvent.click(await screen.findByRole('button', { name: 'Approve' }))
    expect(await screen.findByText(/already approved/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Reject' })).toBeNull()
  })

  it('a proposal the reviewer decided says by the reviewer', async () => {
    serve([code(1)])
    vi.mocked(api.proposal)
      .mockResolvedValueOnce(code(1))
      .mockResolvedValue(code(1, { status: 'approved', via: 'super' }))
    vi.mocked(api.approveProposal).mockRejectedValue(new ApiError(409, 'the proposal is already decided'))
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /run new code/ }))
    await userEvent.click(await screen.findByRole('button', { name: 'Approve' }))
    expect(await screen.findByText('This proposal is already approved by the reviewer.')).toBeInTheDocument()
  })

  it('a proposal the owner decided does not name the reviewer', async () => {
    serve([code(1)])
    vi.mocked(api.proposal)
      .mockResolvedValueOnce(code(1))
      .mockResolvedValue(code(1, { status: 'rejected', via: 'canvas' }))
    vi.mocked(api.approveProposal).mockRejectedValue(new ApiError(409, 'the proposal is already decided'))
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /run new code/ }))
    await userEvent.click(await screen.findByRole('button', { name: 'Approve' }))
    expect(await screen.findByText('This proposal is already rejected.')).toBeInTheDocument()
    expect(screen.queryByText(/by the reviewer/)).toBeNull()
  })

  it('a failed proposal the reviewer approved says by the reviewer in the list', async () => {
    serve([], [code(2, { status: 'failed', via: 'super', error: 'pip broke' })])
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    const item = await screen.findByRole('button', { name: /run new code/ })
    expect(within(item).getByText('by the reviewer')).toBeInTheDocument()
  })

  it('a new version notes what changed against the replaced version', async () => {
    const body = { case: { ...CASE, effect: 'write' as const }, spec: { ...SPEC, effect: 'write' as const }, replaces: 1 }
    serve([node(2, { body })])
    vi.mocked(api.proposal).mockResolvedValue(node(2, { body }))
    vi.mocked(api.libraryVersion).mockResolvedValue({
      spec: { ...SPEC, effect: 'read', secrets: [], packages: ['requests==2.32.3'] },
      version: 1,
    })
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /replacing v1/ }))
    expect(await screen.findByText('was: read')).toBeInTheDocument()
    expect(screen.getByText('was: none')).toBeInTheDocument() // secrets
    expect(screen.getAllByText(/^was:/)).toHaveLength(2) // packages are unchanged
  })

  it('a new version shows the replaced version beside it', async () => {
    serve([node(2, { body: { case: CASE, spec: SPEC, replaces: 1 } })])
    vi.mocked(api.proposal).mockResolvedValue(node(2, { body: { case: CASE, spec: SPEC, replaces: 1 } }))
    vi.mocked(api.libraryVersion).mockResolvedValue({ spec: { ...SPEC, code: 'a\nb\nc' }, version: 1 })
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /replacing v1/ }))
    expect(await screen.findByRole('table', { name: 'Code changes' })).toBeInTheDocument()
    expect(api.libraryVersion).toHaveBeenCalledWith('shout', 1)
    expect(screen.getByText('requests==2.32.3', { exact: false })).toBeInTheDocument()
  })
})

describe('Master proposals', () => {
  const grants = { services: [], limits: '', time_limit: '' }
  const masterRow = (patch: Partial<Proposal> = {}): Proposal => ({
    ...code(5), kind: 'master', code: null,
    body: { case: CASE, spec: { ...SPEC, name: 'loud', title: 'Loud' }, replaces: null, box: 'b' },
    registry_name: 'boxes[loud][v1]',
    versions: [
      { registry_name: 'unsorted[shout][v2]', version: 2 },
      { registry_name: 'boxes[core][v1]', version: 1 },
      { registry_name: 'boxes[loud][v1]', version: 1 },
    ],
    moves: 'In this workflow: box b moves to boxes[loud] v1; other workflows keep their version.',
    test: null,
    ...patch,
  })

  it('lists the versions its approval publishes and what moves', async () => {
    serve([masterRow()])
    vi.mocked(api.proposal).mockResolvedValue(masterRow())
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /add master node Loud/ }))
    const versions = await screen.findByRole('list', { name: 'Versions it publishes' })
    expect(within(versions).getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      'unsorted[shout][v2]', 'boxes[core][v1]', 'boxes[loud][v1]',
    ])
    expect(screen.getByText(/box b moves to boxes\[loud\] v1/)).toBeInTheDocument()
  })

  it('lists every change inside the box under the versions, never clipped', async () => {
    const changes = Array.from({ length: 30 }, (_, i) => `removed node n${i} (text)`)
    changes.push('render: text "old…" → "new…"')
    serve([masterRow({ changes })])
    vi.mocked(api.proposal).mockResolvedValue(masterRow({ changes }))
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /add master node Loud/ }))
    const list = await screen.findByRole('list', { name: 'Changes inside' })
    expect(within(list).getAllByRole('listitem').map((li) => li.textContent)).toEqual(changes)
  })

  it('shows the code of every draft inside: a new one whole, a replacing one beside the version it replaces', async () => {
    const drafts = {
      louder: { ...SPEC, code: 'out = up()\nloud = 1' },
      whisper: { ...SPEC, name: 'whisper', code: 'out = low()' },
    }
    const row = masterRow({
      body: { case: CASE, spec: { ...SPEC, name: 'loud', title: 'Loud', drafts }, replaces: null, box: 'b' },
      drafts: [
        { ...grants, key: 'louder', paths: ['up', 'g.up'], name: 'shout', registry_name: 'unsorted[shout][v4]',
          against: [{ paths: ['up'], version: 1, source: 'box' }, { paths: ['g.up'], version: 3, source: 'latest' }] },
        { ...grants, key: 'whisper', paths: ['w'], name: 'whisper', registry_name: 'boxes[whisper][v1]', against: [] },
      ],
    })
    serve([row])
    vi.mocked(api.proposal).mockResolvedValue(row)
    vi.mocked(api.libraryVersion).mockImplementation(async (_name, version) => ({
      spec: { ...SPEC, code: `out = up()\nold = ${version}` }, version,
    }))
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /add master node Loud/ }))
    const louder = await screen.findByRole('region', { name: 'Draft louder at up, g.up: publishes unsorted[shout][v4]' })
    const diffs = await within(louder).findAllByRole('table', { name: 'Code changes' })
    expect(diffs).toHaveLength(2)
    expect(diffs[0]).toHaveTextContent('v1 (in this box)')
    expect(diffs[0]).toHaveTextContent('old = 1')
    expect(diffs[1]).toHaveTextContent('v3 (latest)')
    expect(diffs[1]).toHaveTextContent('new draft')
    expect(api.libraryVersion).toHaveBeenCalledWith('shout', 1)
    expect(api.libraryVersion).toHaveBeenCalledWith('shout', 3)
    const whisper = screen.getByRole('region', { name: 'Draft whisper at w: publishes boxes[whisper][v1]' })
    expect(within(whisper).getByTestId('code')).toHaveTextContent('out = low()')
  })

  it("shows each draft's grants as a node proposal does, and says so when a draft has no code", async () => {
    const drafts = { louder: { ...SPEC, network: true, lan: true, host_ports: [5000] } }
    const row = masterRow({
      body: { case: CASE, spec: { ...SPEC, name: 'loud', title: 'Loud', drafts }, replaces: null, box: 'b' },
      drafts: [
        { key: 'louder', paths: ['up'], name: 'shout', registry_name: 'unsorted[shout][v2]', against: [],
          services: [{ id: 'speech', title: 'Speech', state: 'new', provider: 'speechco', charge: 'unit', unit: 'call', price: 1 }],
          limits: 'limits: memory 2048 MB', time_limit: 'Time limit: 9 min' },
        { ...grants, key: 'gone', paths: ['x'], name: 'gone', registry_name: 'unsorted[gone][v1]', against: [] },
      ],
    })
    serve([row])
    vi.mocked(api.proposal).mockResolvedValue(row)
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /add master node Loud/ }))
    const louder = await screen.findByRole('region', { name: 'Draft louder at up: publishes unsorted[shout][v2]' })
    const facts = within(louder).getByRole('definition', { name: 'Secrets' })
    expect(facts).toHaveTextContent('TOK')
    expect(facts).toHaveTextContent('SPEECH_KEY (provider speechco)')
    expect(within(louder).getByRole('definition', { name: 'Packages' })).toHaveTextContent('requests==2.32.3')
    expect(within(louder).getByRole('definition', { name: 'Effect' })).toHaveTextContent('read')
    expect(within(louder).getByText('limits: memory 2048 MB')).toBeInTheDocument()
    expect(within(louder).getByText('Time limit: 9 min')).toBeInTheDocument()
    expect(within(louder).getByText(/home network/i)).toBeInTheDocument()
    expect(within(louder).getByText(/Speech/)).toBeInTheDocument()
    const gone = screen.getByRole('region', { name: 'Draft gone at x: publishes unsorted[gone][v1]' })
    expect(gone).toHaveTextContent('This draft has no code in the proposal')
  })

  it('says none when the inside is unchanged, and a new box when there is nothing to compare', async () => {
    serve([masterRow({ changes: [] })])
    vi.mocked(api.proposal).mockResolvedValue(masterRow({ changes: [] }))
    const { unmount } = render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /add master node Loud/ }))
    expect(await screen.findByLabelText('Changes inside')).toHaveTextContent('none')
    unmount()
    serve([masterRow({ changes: null })])
    vi.mocked(api.proposal).mockResolvedValue(masterRow({ changes: null }))
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /add master node Loud/ }))
    expect(await screen.findByLabelText('Changes inside')).toHaveTextContent('a new box')
  })

  it('an approval that was not applied shows why and the new numbers, and stays open', async () => {
    const renumbered = masterRow({
      registry_name: 'boxes[loud][v2]',
      versions: [
        { registry_name: 'unsorted[shout][v3]', version: 3 },
        { registry_name: 'boxes[core][v2]', version: 2 },
        { registry_name: 'boxes[loud][v2]', version: 2 },
      ],
    })
    serve([masterRow()])
    vi.mocked(api.proposal).mockResolvedValueOnce(masterRow()).mockResolvedValue(renumbered)
    vi.mocked(api.approveProposal).mockResolvedValue({ ...masterRow(), not_applied: 'disk full; the page now shows the numbers a retry publishes' })
    const follow = vi.spyOn(useWorkflow.getState(), 'followApprovals')
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /add master node Loud/ }))
    await userEvent.click(await screen.findByRole('button', { name: 'Approve' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Not applied: disk full')
    const versions = screen.getByRole('list', { name: 'Versions it publishes' })
    await waitFor(() => expect(within(versions).getAllByRole('listitem')[0]).toHaveTextContent('unsorted[shout][v3]'))
    expect(screen.getByRole('button', { name: 'Approve' })).toBeEnabled()
    expect(follow).not.toHaveBeenCalled()
    expect(api.proposal).toHaveBeenCalledTimes(2)
  })

  it('approving sends the numbers the row shows, and the new ones after a renumber', async () => {
    const shown = { master: 1, drafts: { louder: 2 }, groups: { c: 1 } }
    const now = { master: 2, drafts: { louder: 3 }, groups: { c: 2 } }
    const row = (versions: typeof shown) => masterRow({ body: { ...masterRow().body, versions } })
    serve([row(shown)])
    vi.mocked(api.proposal).mockResolvedValueOnce(row(shown)).mockResolvedValue(row(now))
    vi.mocked(api.approveProposal).mockResolvedValue({ ...row(now), not_applied: 'the numbers changed; the page shows the new ones' })
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /add master node Loud/ }))
    await userEvent.click(await screen.findByRole('button', { name: 'Approve' }))
    expect(api.approveProposal).toHaveBeenLastCalledWith(5, shown)
    expect(await screen.findByRole('alert')).toHaveTextContent('Not applied: the numbers changed')
    await waitFor(() => expect(screen.getByRole('button', { name: 'Approve' })).toBeEnabled())
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }))
    expect(api.approveProposal).toHaveBeenLastCalledWith(5, now)
  })
})

describe('lineDiff', () => {
  it('pairs equal lines and marks removed and added ones', () => {
    expect(lineDiff('a\nb\nc', 'a\nb2\nc')).toEqual([
      { left: 'a', right: 'a', kind: 'same' },
      { left: 'b', right: null, kind: 'del' },
      { left: null, right: 'b2', kind: 'add' },
      { left: 'c', right: 'c', kind: 'same' },
    ])
  })

  it('handles a pure add, a pure remove and empty text', () => {
    expect(lineDiff('a', 'a\nb')).toEqual([
      { left: 'a', right: 'a', kind: 'same' },
      { left: null, right: 'b', kind: 'add' },
    ])
    expect(lineDiff('a\nb', 'a')).toEqual([
      { left: 'a', right: 'a', kind: 'same' },
      { left: 'b', right: null, kind: 'del' },
    ])
    expect(lineDiff('', '')).toEqual([{ left: '', right: '', kind: 'same' }])
    expect(lineDiff('', 'x')).toEqual([
      { left: '', right: null, kind: 'del' },
      { left: null, right: 'x', kind: 'add' },
    ])
  })
})

describe('a decided proposal reloads what the canvas knows', () => {
  beforeEach(() => {
    vi.mocked(api.nodes).mockResolvedValue([])
    vi.mocked(api.workflowWaiting).mockResolvedValue({ nodes: [] })
    useWorkflow.setState({ workflow: { slug: 'wf', nodes: [], edges: [] } as never })
  })

  it('reloads the registry and the waiting code when a proposal leaves the list (decided on the phone)', async () => {
    serve([node(2)])
    await useApprovals.getState().refresh()
    expect(api.nodes).not.toHaveBeenCalled()
    serve([])
    await useApprovals.getState().refresh()
    await waitFor(() => expect(api.nodes).toHaveBeenCalled())
    expect(api.workflowWaiting).toHaveBeenCalledWith('wf')
  })

  it('reloads the registry when the canvas approves', async () => {
    serve([node(2)])
    vi.mocked(api.proposal).mockResolvedValue(node(2))
    vi.mocked(api.approveProposal).mockResolvedValue(node(2, { status: 'approved' }))
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /add node Shout/ }))
    await userEvent.click(await screen.findByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(api.nodes).toHaveBeenCalled())
  })
})

describe('Proposal network text', () => {
  const open = async (p: Proposal, name: RegExp) => {
    serve([p])
    vi.mocked(api.proposal).mockResolvedValue(p)
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name }))
    await screen.findByLabelText('Reason')
  }

  it('a library node that asks for network and the LAN shows both lines', async () => {
    await open(node(1, { body: { case: CASE, spec: { ...SPEC, network: true, lan: true }, replaces: null } }), /add node Shout/)
    expect(screen.getByText('network: on')).toBeInTheDocument()
    expect(screen.getByText('home network: on')).toBeInTheDocument()
  })

  it('a Python code proposal reads the lines from its code text', async () => {
    await open(code(1, { code: ['effect:read\nnetwork:on\nprint(1)'] }), /run new code/)
    expect(screen.getByText('network: on')).toBeInTheDocument()
    expect(screen.queryByText('home network: on')).toBeNull()
  })

  it('a node without network shows neither line', async () => {
    await open(code(1), /run new code/)
    expect(screen.queryByText('network: on')).toBeNull()
    expect(screen.queryByText('home network: on')).toBeNull()
  })
})


describe('Proposal services', () => {
  it('proposal lists new and conflicting services', async () => {
    const p = node(1, {
      services: [
        { id: 'pdf-parse', title: 'PDF parsing', charge: 'unit', unit: 'page', per: 1000, price: 1.5, key: null, state: 'new' },
        {
          id: 'speech', title: 'Speech', charge: 'hour', unit: null, per: 1, price: 0.5, key: null, state: 'conflict',
          existing: { title: 'Speech', charge: 'hour', unit: null, per: 1, price: 0.3, key: null },
          note: 'exists already; the node will use the existing price',
        },
        { id: 'maps', title: 'Maps', charge: 'unit', unit: 'request', per: 1, price: null, key: 'MAPS_KEY', state: 'existing' },
        { id: 'gone', state: 'existing' },
      ],
    })
    serve([p])
    vi.mocked(api.proposal).mockResolvedValue(p)
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /add node Shout/ }))
    const list = await screen.findByRole('list', { name: 'Services' })
    const item = (id: string) => within(within(list).getByTestId(`pp-service-${id}`))
    expect(item('pdf-parse').getByText('PDF parsing, $1.50 per 1000 page')).toBeInTheDocument()
    expect(item('pdf-parse').getByText('new service')).toBeInTheDocument()
    expect(item('speech').getByText('exists already; the node will use the existing price')).toBeInTheDocument()
    expect(item('speech').getByText('proposed: $0.50 per hour')).toBeInTheDocument()
    expect(item('speech').getByText('existing: $0.30 per hour')).toBeInTheDocument()
    expect(item('speech').queryByText('new service')).toBeNull()
    expect(item('maps').getByText('Maps, no price')).toBeInTheDocument()
    expect(item('gone').getByText('gone')).toBeInTheDocument()
  })

  it('Secrets lists every key the node gets, a conflict showing the existing key', async () => {
    const p = node(1, {
      services: [
        { id: 'runpod-gpu', title: 'GPU', charge: 'hour', unit: null, per: 1, price: 0.69, key: 'RUNPOD_API_KEY', state: 'existing' },
        {
          id: 'clash', title: 'Clash', charge: 'hour', unit: null, per: 1, price: 9, key: 'NEW_KEY', state: 'conflict',
          existing: { title: 'Clash', charge: 'hour', unit: null, per: 1, price: 2, key: 'OLD_KEY' },
        },
        { id: 'pdf', title: 'PDF', charge: 'unit', unit: 'page', per: 1, price: 1, key: 'SOME_EXISTING_SECRET', state: 'new' },
        { id: 'free', title: 'Free', charge: 'hour', unit: null, per: 1, price: null, key: null, state: 'existing' },
        { id: 'gone', state: 'existing' },
      ],
    })
    serve([p])
    vi.mocked(api.proposal).mockResolvedValue(p)
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /add node Shout/ }))
    const dd = (await screen.findByText('Secrets', { selector: 'dt' })).nextElementSibling
    expect(dd?.textContent).toBe(
      'TOK, RUNPOD_API_KEY (service runpod-gpu), OLD_KEY (service clash), SOME_EXISTING_SECRET (service pdf)',
    )
  })

  it('a node without services shows no Services list', async () => {
    serve([node(1)])
    vi.mocked(api.proposal).mockResolvedValue(node(1))
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /add node Shout/ }))
    await screen.findByLabelText('Reason')
    expect(screen.queryByRole('list', { name: 'Services' })).toBeNull()
  })
})

describe('Proposal providers and limits', () => {
  const open = async (p: Proposal, name: RegExp) => {
    serve([p])
    vi.mocked(api.proposal).mockResolvedValue(p)
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name }))
  }
  const RUNPOD = {
    id: 'pod4090', title: 'RTX pod', charge: 'hour' as const, unit: null, per: 1, price: 0.69, key: null,
    provider: 'runpod', gpu: { type: 'NVIDIA GeForce RTX 4090', count: 1 },
    provider_kind: 'runpod' as const, provider_title: 'RunPod', provider_state: 'new' as const, state: 'new' as const,
  }

  it('runpod row on the proposal card', async () => {
    const p = node(1, {
      body: { case: CASE, spec: SPEC, replaces: null, new_providers: { runpod: { title: 'RunPod', kind: 'runpod', key: 'RUNPOD_API_KEY' } } },
      services: [RUNPOD],
    })
    await open(p, /add node Shout/)
    const li = await screen.findByTestId('pp-service-pod4090')
    expect(li.textContent).toContain('RunPod (new) 1× NVIDIA GeForce RTX 4090, $0.69/h, started and stopped by TeamAI')
  })

  it('a local service shows its title and where it is', async () => {
    const p = node(1, {
      services: [{ id: 'redis', title: 'Redis', state: 'existing', local: true, where: 'this machine', note: 'a cache' }],
    })
    await open(p, /add node Shout/)
    const li = await screen.findByTestId('pp-service-redis')
    expect(li.textContent).toContain('Redis (local, this machine)')
  })

  it('a local service without where shows (local) alone', async () => {
    const p = node(1, { services: [{ id: 'redis', title: 'Redis', state: 'existing', local: true }] })
    await open(p, /add node Shout/)
    const li = await screen.findByTestId('pp-service-redis')
    expect(li.textContent).toContain('Redis (local)')
    expect(li.textContent).not.toContain('this machine')
  })

  it('runpod key not in Secrets', async () => {
    const p = node(1, {
      body: {
        case: CASE, spec: SPEC, replaces: null,
        new_providers: {
          runpod: { title: 'RunPod', kind: 'runpod', key: 'RUNPOD_API_KEY' },
          kitchen: { title: 'Kitchen', kind: 'plain', key: 'KITCHEN_KEY' },
        },
      },
      services: [
        RUNPOD,
        { ...RUNPOD, id: 'pod2', provider_state: 'new' },
        { id: 'oven', title: 'Oven', charge: 'hour', price: 1, key: null, provider: 'kitchen', provider_kind: 'plain', provider_title: 'Kitchen', provider_state: 'new', state: 'new' },
        { id: 'fridge', title: 'Fridge', charge: 'hour', price: 1, key: null, provider: 'kitchen', provider_kind: 'plain', provider_title: 'Kitchen', provider_state: 'new', state: 'new' },
        { id: 'tts', title: 'Speech', charge: 'hour', price: 1, key: null, provider: 'speechco', provider_kind: 'plain', provider_title: 'SpeechCo', provider_state: 'existing', state: 'existing' },
      ],
    })
    await open(p, /add node Shout/)
    const dd = (await screen.findByText('Secrets', { selector: 'dt' })).nextElementSibling
    await waitFor(() => expect(dd?.textContent).toContain('SPEECH_KEY (provider speechco)'))
    expect(dd?.textContent).toBe('TOK, KITCHEN_KEY (provider kitchen), SPEECH_KEY (provider speechco)')
    expect(document.body.textContent).not.toContain('RUNPOD_API_KEY')
  })

  const limits = (patch: Partial<Proposal> = {}): Proposal => ({
    ...code(7),
    kind: 'limits',
    body: { case: undefined as never, budget_usd: 5, ceiling_usd: 10, reason: 'last 3 runs cost $3.10 to $4.20' },
    code: null,
    ...patch,
  })

  it('limits proposal card', async () => {
    vi.mocked(api.workflowLimits).mockResolvedValue({ budget_usd: null, ceiling_usd: 2, paid_nodes: [] })
    vi.mocked(api.approveProposal).mockResolvedValue({ ...limits(), status: 'approved' })
    await open(limits(), /change the spending limits/)
    expect(await screen.findByText('none → $5.00')).toBeInTheDocument()
    expect(screen.getByText('$2.00 → $10.00')).toBeInTheDocument()
    expect(screen.getByText('last 3 runs cost $3.10 to $4.20')).toBeInTheDocument()
    expect(api.workflowLimits).toHaveBeenCalledWith('wf')
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }))
    expect(api.approveProposal).toHaveBeenCalledWith(7)
  })

  it('a limits proposal can be rejected with a reason', async () => {
    vi.mocked(api.workflowLimits).mockResolvedValue({ budget_usd: null, ceiling_usd: null, paid_nodes: [] })
    vi.mocked(api.rejectProposal).mockResolvedValue({ ...limits(), status: 'rejected' })
    await open(limits(), /change the spending limits/)
    await userEvent.type(await screen.findByLabelText('Reason'), 'too much')
    await userEvent.click(screen.getByRole('button', { name: 'Reject' }))
    expect(api.rejectProposal).toHaveBeenCalledWith(7, 'too much')
  })

  it('registry proposal lists each node and its new family', async () => {
    const p: Proposal = {
      ...code(8), kind: 'registry', code: null,
      body: {
        assign: { 'tp-runpod': { family: 'template-picker', variant: 'runpod' } },
        families: { 'template-picker': 'Pick a pod template' },
        reason: 'group the pickers',
      },
    }
    await open(p, /sort library nodes into the registry/)
    expect(await screen.findByText('tp-runpod → template-picker[runpod]')).toBeInTheDocument()
    expect(screen.getByText('Pick a pod template')).toBeInTheDocument()
    expect(screen.getByText('group the pickers')).toBeInTheDocument()
  })

  it('node proposal shows the registry name the version gets', async () => {
    const p = node(9, {
      body: { case: CASE, spec: SPEC, replaces: null, family: 'shouters', variant: 'loud' },
      registry_name: 'shouters[loud][v1]',
    })
    await open(p, /add node Shout/)
    const dd = (await screen.findByText('Registry', { selector: 'dt' })).nextElementSibling
    expect(dd?.textContent).toBe('shouters[loud][v1]')
  })

  it('a new version without family shows the registry name it keeps', async () => {
    const p = node(10, { body: { case: CASE, spec: SPEC, replaces: 1 }, registry_name: 'shouters[loud][v2]' })
    vi.mocked(api.libraryVersion).mockResolvedValue({ spec: SPEC, version: 1 })
    await open(p, /change Shout/)
    const dd = (await screen.findByText('Registry', { selector: 'dt' })).nextElementSibling
    expect(dd?.textContent).toBe('shouters[loud][v2]')
  })

  it('node proposal shows a new family description', async () => {
    const p = node(11, {
      body: { case: CASE, spec: SPEC, replaces: null, family: 'shouters', variant: 'loud', family_description: 'Shouts text' },
      registry_name: 'shouters[loud][v1]',
    })
    await open(p, /add node Shout/)
    const dd = (await screen.findByText('New family', { selector: 'dt' })).nextElementSibling
    expect(dd?.textContent).toBe('shouters: Shouts text')
  })

  it('registry proposal shows a moved node and a changed family as changes', async () => {
    const p: Proposal = {
      ...code(12), kind: 'registry', code: null,
      body: {
        assign: { runpod: { family: 'pods', variant: 'runpod' } },
        families: { pods: 'Starts pods', 'image-render': 'New words' },
        was: { runpod: { family: 'image-render', variant: 'comfyui' } },
        families_was: { 'image-render': 'Old words' },
        reason: 'pods are their own thing',
      },
    }
    await open(p, /sort library nodes into the registry/)
    expect(await screen.findByText('runpod → pods[runpod] (was image-render[comfyui])')).toBeInTheDocument()
    const added = screen.getByLabelText('New families')
    expect(added.textContent).toBe('podsStarts pods')
    const changed = screen.getByLabelText('Changed families')
    expect(changed.textContent).toBe('image-render"New words" (was "Old words")')
  })
})

const PASSED_TEST = {
  id: 9, status: 'passed' as const, inputs: { text: 'hi' }, expected: { out: { equals: 3 } },
  checks: [{ output: 'out', expected: { equals: 3 }, actual: 3, ok: true, note: '' }],
  outputs: { out: 3 }, reached: [], log: '', cost: 0,
}

const waitingTest = (id: number): TestRecord => ({
  id, workflow_slug: 'wf', status: 'waiting', spec_hash: 'h', run_id: null, outputs: null, checks: null,
  reached: null, log: null, error: null, cost: null, created: 1, decided_at: null, via: null, finished_at: null,
  body: {
    target: { spec: { ...SPEC, title: 'Speak', secrets: ['TOK'], services: ['tts'] } },
    inputs: {}, expected: { out: { present: true } }, config: {},
  },
})

describe('Proposals with tests', () => {
  it('a node proposal shows its test results above Approve', async () => {
    serve([node(2, { test: PASSED_TEST })])
    vi.mocked(api.proposal).mockResolvedValue(node(2, { test: PASSED_TEST }))
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /add node Shout/ }))
    const status = await screen.findByText('Passed: 1/1 outputs as expected')
    const approve = screen.getByRole('button', { name: 'Approve' })
    expect(status.compareDocumentPosition(approve) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('says so when a node proposal has no test, or its test is gone', async () => {
    serve([node(2, { test: null }), node(3, { test: { id: 5, status: 'missing' } })])
    vi.mocked(api.proposal).mockImplementation(async (id) =>
      id === 2 ? node(2, { test: null }) : node(3, { test: { id: 5, status: 'missing' } }),
    )
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 2' }))
    const items = await screen.findAllByRole('button', { name: /add node Shout/ })
    await userEvent.click(items[1]) // newest first: #2
    expect(await screen.findByText('No test: proposed before tests were required')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Back' }))
    await userEvent.click((await screen.findAllByRole('button', { name: /add node Shout/ }))[0])
    expect(await screen.findByText('Test #5 is no longer kept')).toBeInTheDocument()
  })

  it('a sites proposal shows the new and old sites', async () => {
    const sites = {
      ...code(4), kind: 'sites' as const, code: null,
      body: { service: 'speechco-tts', sites: ['api.example.com', '*.example.org'], was: [], reason: 'it calls the api' },
    }
    serve([sites])
    vi.mocked(api.proposal).mockResolvedValue(sites)
    vi.mocked(api.approveProposal).mockResolvedValue({ ...sites, status: 'approved' })
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /Sites of speechco-tts/ }))
    const now = within(await screen.findByRole('list', { name: 'New sites' }))
    expect(now.getAllByRole('listitem').map((l) => l.textContent)).toEqual(['api.example.com', '*.example.org'])
    expect(within(screen.getByRole('list', { name: 'Old sites' })).getByText('none')).toBeInTheDocument()
    expect(screen.getByText('it calls the api')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }))
    expect(api.approveProposal).toHaveBeenCalledWith(4)
  })

  it('a group proposal names the nodes, says nothing inside changes, and is approved plainly', async () => {
    const grouping = {
      ...code(6), kind: 'group' as const, code: null,
      body: { nodes: ['grab', 'review'], title: 'Stills', why: 'the canvas is crowded' },
    }
    serve([grouping])
    vi.mocked(api.proposal).mockResolvedValue(grouping)
    vi.mocked(api.approveProposal).mockResolvedValue({ ...grouping, status: 'approved' })
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /group 2 nodes into Stills/ }))
    const nodes = within(await screen.findByRole('list', { name: 'Nodes' }))
    expect(nodes.getAllByRole('listitem').map((l) => l.textContent)).toEqual(['grab', 'review'])
    expect(screen.getByText('Nothing inside changes: every node runs as before.')).toBeInTheDocument()
    expect(screen.getByText('the canvas is crowded')).toBeInTheDocument()
    expect(screen.queryByText('Secrets')).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }))
    expect(api.approveProposal).toHaveBeenCalledWith(6)
  })

  const open = async (p: Proposal, line: string) => {
    serve([p])
    vi.mocked(api.proposal).mockResolvedValue(p)
    vi.mocked(api.approveProposal).mockResolvedValue({ ...p, status: 'approved' })
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: new RegExp(line.replace(/[[\]()]/g, '\\$&')) }))
    return await screen.findByText(line, { selector: '.pp-title' })
  }

  it('a box agent proposal names the box, the profile, what it replaces and why', async () => {
    const p: Proposal = {
      ...code(7), kind: 'box_agent', code: null,
      body: { node: 'g1', profile: 'watch', instructions: 'Rerun flaky steps.', why: 'it fails at night', was: { profile: 'ops', instructions: '' } },
    }
    await open(p, 'give box g1 the agent watch')
    expect(screen.getByText('Rerun flaky steps.')).toBeInTheDocument()
    expect(screen.getByText('it fails at night')).toBeInTheDocument()
    expect(screen.getByText(/was: ops/)).toBeInTheDocument()
    expect(screen.queryByText('Secrets')).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }))
    expect(api.approveProposal).toHaveBeenCalledWith(7)
  })

  it('a box agent proposal with no profile removes the agent', async () => {
    const p: Proposal = {
      ...code(8), kind: 'box_agent', code: null,
      body: { node: 'g1', profile: null, instructions: '', why: 'not needed', was: { profile: 'ops', instructions: '' } },
    }
    await open(p, 'remove the agent of box g1')
  })

  it('a profile proposal lists its actions, or read only, and what it had', async () => {
    const p: Proposal = {
      ...code(9), kind: 'profile', code: null,
      body: { name: 'ops', actions: ['restart_service', 'stop_service'], why: 'the service hangs', was: ['restart_service'] },
    }
    await open(p, 'profile ops: restart_service, stop_service')
    expect(screen.getByText('the service hangs')).toBeInTheDocument()
    const now = within(screen.getByRole('list', { name: 'May' }))
    expect(now.getAllByRole('listitem').map((l) => l.textContent)).toEqual(['Restart its service', 'Stop its service'])
    const before = within(screen.getByRole('list', { name: 'Had' }))
    expect(before.getAllByRole('listitem').map((l) => l.textContent)).toEqual(['Restart its service'])
    cleanup()
    await open({ ...p, id: 10, body: { name: 'look', actions: [], why: 'only watch', was: null } }, 'profile look: read only')
    expect(screen.getByText('a new profile')).toBeInTheDocument()
  })

  it('a box agent proposal without what it replaces claims nothing about it', async () => {
    const p: Proposal = {
      ...code(12), kind: 'box_agent', code: null, body: { node: 'g1', profile: 'watch', instructions: '', why: 'w' },
    }
    await open(p, 'give box g1 the agent watch')
    expect(screen.queryByText(/was:/)).toBeNull()
  })

  it('a service stop proposal without minutes does not say "undefined"', async () => {
    const p: Proposal = { ...code(13), kind: 'service_stop', code: null, body: { node_id: 'comfy', why: 'w' } }
    await open(p, 'stop service comfy')
    expect(screen.queryByText(/undefined/)).toBeNull()
  })

  it('a service stop proposal names the service and when it stops', async () => {
    const p: Proposal = {
      ...code(11), kind: 'service_stop', code: null,
      body: { run_id: 'r1', node_id: 'comfy', minutes: 15, why: 'the run is done with it' },
    }
    await open(p, 'stop service comfy in 15 min')
    expect(screen.getByText('the run is done with it')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }))
    expect(api.approveProposal).toHaveBeenCalledWith(11)
  })

  it('a waiting test can be approved from the panel', async () => {
    serve([])
    vi.mocked(api.services).mockResolvedValue({
      providers: [{ id: 'speechco', title: 'SpeechCo', kind: 'plain', key: 'SPEECH_KEY', source: 'local', key_state: 'set' }],
      services: [{
        id: 'tts', title: 'Speech', charge: 'unit', unit: 'char', per: 1000, price: 0.5, key: null,
        provider: 'speechco', sites: ['api.example.com'], source: 'local', key_state: 'set',
      }],
      errors: [],
    })
    vi.mocked(api.waitingTests).mockResolvedValue([waitingTest(11)])
    vi.mocked(api.approveTest).mockImplementation(async () => {
      vi.mocked(api.waitingTests).mockResolvedValue([])
      return { ...waitingTest(11), status: 'running' }
    })
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 0' }))
    const section = within(await screen.findByRole('region', { name: 'Tests waiting for you' }))
    expect(section.getByText(/Speak/)).toBeInTheDocument()
    expect(section.getByText(/TOK/)).toBeInTheDocument()
    expect(section.getByText(/SPEECH_KEY/)).toBeInTheDocument()
    expect(await section.findByText(/\$0\.50 per 1000 char/)).toBeInTheDocument()
    expect(section.getByText(/api\.example\.com/)).toBeInTheDocument()
    await userEvent.click(section.getByRole('button', { name: 'Approve' }))
    expect(api.approveTest).toHaveBeenCalledWith(11)
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Tests waiting for you' })).toBeNull())
  })

  it('a waiting test shows its code folded, its packages, network and sites, and what goes back', async () => {
    serve([])
    vi.mocked(api.services).mockResolvedValue({
      providers: [],
      services: [{
        id: 'tts', title: 'Speech', charge: 'unit', unit: 'char', per: 1000, price: 0.5, key: 'TTS_KEY',
        provider: null, sites: ['api.example.com'], source: 'local', key_state: 'set',
      }],
      errors: [],
    })
    const t = waitingTest(11)
    t.body.target.spec = { ...t.body.target.spec!, network: true, code: 'print(secrets["TOK"][::-1])' }
    vi.mocked(api.waitingTests).mockResolvedValue([t])
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 0' }))
    const section = within(await screen.findByRole('region', { name: 'Tests waiting for you' }))
    expect(section.getByText('Unreviewed code. Its outputs and log go back to the Operator.')).toBeInTheDocument()
    const code = section.getByText('Code').closest('details')!
    expect(code).not.toHaveAttribute('open')
    expect(within(code).getByTestId('code')).toHaveTextContent('print(secrets["TOK"][::-1])')
    await userEvent.click(section.getByText('Code'))
    expect(code).toHaveAttribute('open')
    expect(section.getByText('requests==2.32.3')).toBeInTheDocument()
    expect(section.getByText('network: on')).toBeInTheDocument()
    expect(within(section.getByTestId('pp-test-sites')).getByText('api.example.com')).toBeInTheDocument()
  })

  it("a waiting draft names the home network and this machine's ports it asks for", async () => {
    serve([])
    const t = waitingTest(14)
    t.body.target.spec = { ...t.body.target.spec!, services: [], secrets: [], network: true, lan: true, host_ports: [11434, 6379] }
    vi.mocked(api.waitingTests).mockResolvedValue([t])
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 0' }))
    const section = within(await screen.findByRole('region', { name: 'Tests waiting for you' }))
    expect(section.getByText('Home network')).toBeInTheDocument()
    expect(section.getByText("This machine's ports: 11434, 6379")).toBeInTheDocument()
    expect(section.getByText('Unreviewed code. Its outputs and log go back to the Operator.')).toBeInTheDocument()
    expect(within(section.getByTestId('pp-test-sites')).getByText(/not limited/)).toBeInTheDocument()
  })

  it('a waiting test names where it reaches a local service directly', async () => {
    serve([])
    const t = {
      ...waitingTest(15),
      overlaps: [
        'port 6379 is Cache; this test reaches it directly, without its test settings.',
        'REDIS_KEY is the key of Cache, not its test key.',
      ],
    }
    t.body.target.spec = { ...t.body.target.spec!, services: [], network: true, host_ports: [6379] }
    vi.mocked(api.waitingTests).mockResolvedValue([t])
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 0' }))
    const section = within(await screen.findByRole('region', { name: 'Tests waiting for you' }))
    expect(section.getByText('port 6379 is Cache; this test reaches it directly, without its test settings.')).toBeInTheDocument()
    expect(section.getByText('REDIS_KEY is the key of Cache, not its test key.')).toBeInTheDocument()
  })

  it('a waiting test names each real folder it reads, read-only', async () => {
    serve([])
    const t = {
      ...waitingTest(16),
      storage_reads: [
        { port: 'media', storage_id: 's1', title: 'Photos', kind: 'folder' },
        { port: 'cache', storage_id: 's2', title: 'Scratch', kind: 'managed' },
      ],
    }
    vi.mocked(api.waitingTests).mockResolvedValue([t])
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 0' }))
    const section = within(await screen.findByRole('region', { name: 'Tests waiting for you' }))
    expect(section.getByText('Reads your files: media ← Photos (a folder you chose), read-only')).toBeInTheDocument()
    expect(section.getByText('Reads your files: cache ← Scratch (managed folder), read-only')).toBeInTheDocument()
  })

  it('a waiting test says a folder it reads can no longer be given', async () => {
    serve([])
    const t = {
      ...waitingTest(17),
      storage_reads: [{ port: 'media', storage_id: 's1', title: 's1', kind: '', problem: 'no Storage node s1' }],
    }
    vi.mocked(api.waitingTests).mockResolvedValue([t])
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 0' }))
    const section = within(await screen.findByRole('region', { name: 'Tests waiting for you' }))
    expect(section.getByText('Reads your files: media ← s1, read-only — can no longer be given: no Storage node s1')).toBeInTheDocument()
  })

  it('a waiting test names a local service it uses as local, with where it is', async () => {
    serve([])
    vi.mocked(api.services).mockResolvedValue({
      providers: [],
      services: [],
      local_services: [{
        id: 'redis', title: 'Cache', address: '127.0.0.1:6379', note: '', settings: {}, key: null,
        test_settings: {}, test_key: null, tests: 'open', host: '127.0.0.1', port: 6379, where: 'this machine',
        key_state: 'none', test_key_state: 'none', test_problem: null, run_problem: null,
      }],
      errors: [],
    })
    const t = waitingTest(16)
    t.body.target.spec = { ...t.body.target.spec!, services: ['redis'] }
    vi.mocked(api.waitingTests).mockResolvedValue([t])
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 0' }))
    const section = within(await screen.findByRole('region', { name: 'Tests waiting for you' }))
    expect(await section.findByText('Cache (local, this machine)')).toBeInTheDocument()
  })

  it('a waiting library test without network says it has none', async () => {
    serve([])
    const t = waitingTest(13)
    t.body.target = { library: { name: 'shout', version: 2 } }
    vi.mocked(api.libraryVersion).mockResolvedValue({ spec: { ...SPEC, code: 'x = 1' }, version: 2 } as never)
    vi.mocked(api.waitingTests).mockResolvedValue([t])
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 0' }))
    const section = within(await screen.findByRole('region', { name: 'Tests waiting for you' }))
    expect(await section.findByTestId('code')).toHaveTextContent('x = 1')
    expect(within(section.getByTestId('pp-test-sites')).getByText('none: no network')).toBeInTheDocument()
  })

  it('a waiting test of a workflow that is not open raises the badge and shows in the panel', async () => {
    useWorkflow.setState({ workflow: { slug: 'open-one', revision: 1 } as never })
    serve([])
    vi.mocked(api.waitingTests).mockResolvedValue([{ ...waitingTest(12), workflow_slug: 'elsewhere' }])
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    const section = within(await screen.findByRole('region', { name: 'Tests waiting for you' }))
    expect(section.getByText(/Test #12 of elsewhere/)).toBeInTheDocument()
    expect(screen.queryByText('Nothing is waiting for you.')).toBeNull()
  })

  it('a waiting test can be rejected, and a 409 refreshes the list', async () => {
    serve([])
    vi.mocked(api.waitingTests).mockResolvedValue([waitingTest(11)])
    vi.mocked(api.rejectTest).mockImplementation(async () => {
      vi.mocked(api.waitingTests).mockResolvedValue([])
      throw new ApiError(409, 'the test is not waiting for you')
    })
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 0' }))
    const section = within(await screen.findByRole('region', { name: 'Tests waiting for you' }))
    await userEvent.click(section.getByRole('button', { name: 'Reject' }))
    expect(api.rejectTest).toHaveBeenCalledWith(11)
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Tests waiting for you' })).toBeNull())
  })
})

const DEPLOY_KEY = 'sk-approve-ZZZZ-4242'
const deployProposal = (id: number, patch: Partial<Proposal> = {}): Proposal => ({
  id, workflow_slug: 'flow', kind: 'deploy',
  body: { server: 'box', version: 2, listen_tailnet: false, agents_provider: null, agents_model: null } as never,
  code: null, status: 'pending', reason: null, error: null, created: 1, decided_at: null, via: null, ...patch,
})

describe('Deploy proposals', () => {
  async function openDeploy(p: Proposal) {
    serve([p])
    vi.mocked(api.proposal).mockResolvedValue(p)
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /deploy flow v2 to box/ }))
  }

  it('shows the summary and one key field per key, and approves with the keys only in the body', async () => {
    vi.mocked(deployOpsApi.preview).mockResolvedValue({
      summary: 'package: flow v2\nport: 7450', keys_needed: ['provider:openai', 'secret:TOKEN'], agent_providers: [], problems: [],
    })
    vi.mocked(deployOpsApi.approve).mockResolvedValue(deployProposal(5, { status: 'approved' }))
    await openDeploy(deployProposal(5))
    expect(await screen.findByText(/port: 7450/)).toBeInTheDocument()
    expect(deployOpsApi.preview).toHaveBeenCalledWith('box', 'flow', 2, null)
    const a = screen.getByLabelText('provider:openai')
    const b = screen.getByLabelText('secret:TOKEN')
    expect(a).toHaveAttribute('type', 'password')
    const approve = screen.getByRole('button', { name: 'Approve' })
    expect(approve).toBeDisabled()
    await userEvent.type(a, DEPLOY_KEY)
    expect(approve).toBeDisabled()
    await userEvent.type(b, 'tok-value-1234')
    expect(approve).toBeEnabled()
    await userEvent.click(approve)
    await waitFor(() => expect(deployOpsApi.approve).toHaveBeenCalledWith(5, { 'provider:openai': DEPLOY_KEY, 'secret:TOKEN': 'tok-value-1234' }, null))
    expect(localStorage.length === 0 || !JSON.stringify({ ...localStorage }).includes(DEPLOY_KEY)).toBe(true)
  })

  it('asks for the agents provider and model on the approval page', async () => {
    vi.mocked(deployOpsApi.preview).mockImplementation(async (_s, _w, _v, provider) => ({
      summary: 'package: flow v2', keys_needed: provider ? [`provider:${provider}`] : [], agent_providers: ['anthropic'],
      agent_models: { anthropic: ['small-1'] }, problems: [],
    }))
    vi.mocked(deployOpsApi.approve).mockResolvedValue(deployProposal(6, { status: 'approved' }))
    await openDeploy(deployProposal(6))
    await screen.findByText('package: flow v2')
    expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled()
    await userEvent.selectOptions(screen.getByLabelText('Agents provider'), 'anthropic')
    await userEvent.selectOptions(await screen.findByLabelText('Agents model'), 'small-1')
    await userEvent.type(await screen.findByLabelText('provider:anthropic'), DEPLOY_KEY)
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() =>
      expect(deployOpsApi.approve).toHaveBeenCalledWith(6, { 'provider:anthropic': DEPLOY_KEY }, { provider: 'anthropic', model: 'small-1' }),
    )
  })

  it('shows a stale proposal refusal verbatim and empties the keys', async () => {
    vi.mocked(deployOpsApi.preview).mockResolvedValue({ summary: 'update', keys_needed: ['provider:openai'], agent_providers: [], problems: [] })
    vi.mocked(deployOpsApi.approve).mockRejectedValue(new ApiError(409, 'the deployment changed since this was asked: ask again'))
    await openDeploy(deployProposal(7))
    const field = await screen.findByLabelText('provider:openai')
    await userEvent.type(field, DEPLOY_KEY)
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }))
    expect(await screen.findByText('the deployment changed since this was asked: ask again')).toBeInTheDocument()
    expect(screen.getByLabelText('provider:openai')).toHaveValue('')
  })

  it('a settings push asks for the keys it names; a remove asks for none', async () => {
    const push = deployProposal(8, { kind: 'settings_push', body: { server: 'box', keys: ['secret:TOKEN'], destinations: true, rotate_hook: false, from_version: 2 } as never })
    vi.mocked(deployOpsApi.approve).mockResolvedValue({ ...push, status: 'approved' })
    serve([push])
    vi.mocked(api.proposal).mockResolvedValue(push)
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /push settings to flow on box/ }))
    const field = await screen.findByLabelText('secret:TOKEN')
    expect(screen.getByText(/destinations rewritten: yes/)).toBeInTheDocument()
    await userEvent.type(field, 'tok-value-1234')
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(deployOpsApi.approve).toHaveBeenCalledWith(8, { 'secret:TOKEN': 'tok-value-1234' }, null))
    expect(deployOpsApi.preview).not.toHaveBeenCalled()
  })

  it('a remove shows the size of the stored data, and Approve waits for it', async () => {
    const remove = deployProposal(9, { kind: 'remove', body: { server: 'box', from_version: 2 } as never })
    let answer: (n: number) => void = () => {}
    vi.mocked(deployOpsApi.size).mockReturnValue(new Promise((r) => (answer = r)))
    vi.mocked(deployOpsApi.approve).mockResolvedValue({ ...remove, status: 'approved' })
    serve([remove])
    vi.mocked(api.proposal).mockResolvedValue(remove)
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /remove flow from box/ }))
    expect(await screen.findByText(/Stored data: …/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled()
    await act(async () => answer(5_242_880))
    expect(await screen.findByText(/Stored data: 5\.0 MB/)).toBeInTheDocument()
    expect(deployOpsApi.size).toHaveBeenCalledWith('box', 'flow')
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(deployOpsApi.approve).toHaveBeenCalledWith(9, {}, null))
  })

  it('a remove whose size cannot be read says so and can still be approved', async () => {
    const remove = deployProposal(10, { kind: 'remove', body: { server: 'box', from_version: 2 } as never })
    vi.mocked(deployOpsApi.size).mockRejectedValue(new ApiError(502, 'box did not answer'))
    serve([remove])
    vi.mocked(api.proposal).mockResolvedValue(remove)
    render(<Proposals />)
    await userEvent.click(await screen.findByRole('button', { name: 'Proposals 1' }))
    await userEvent.click(await screen.findByRole('button', { name: /remove flow from box/ }))
    expect(await screen.findByText(/Stored data: unknown \(box did not answer\)/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Approve' })).toBeEnabled()
  })

  it('Approve stays disabled while the preview lists problems', async () => {
    vi.mocked(deployOpsApi.preview).mockResolvedValue({ summary: '', keys_needed: [], agent_providers: [], problems: ['package flow v2: no such build'] })
    await openDeploy(deployProposal(11))
    expect(await screen.findByText('package flow v2: no such build')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled()
  })
})
