import { act, cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { decideWrite: vi.fn(), blob: vi.fn() } }
})

import { api } from '../api/client'
import WriteApprovalDialog from '../components/WriteApprovalDialog'
import { useApprovals } from '../store/approvals'
import { applyEvent, initialRunData, useRun } from '../store/run'
import { useWorkflow } from '../store/workflow'
import type { EventType, RunEvent, RunRecord } from '../types'

let seq = 0
function ev(type: EventType, payload: Record<string, unknown>): RunEvent {
  seq += 1
  return { seq, run_id: 'run-1', ts: 1_760_000_000 + seq, type, node_id: 'send', iteration: 1, payload }
}
const feed = (e: RunEvent) => act(() => useRun.setState((s) => applyEvent(s, e, (id) => id)))

beforeEach(() => {
  vi.mocked(api.decideWrite).mockReset().mockResolvedValue({})
  vi.mocked(api.blob).mockReset()
  useApprovals.setState({ hiddenWrites: [], focusedWrite: null })
  useRun.setState({ ...initialRunData(), run: { id: 'run-1' } as RunRecord, status: 'running' })
  useWorkflow.setState({ workflow: { nodes: [{ id: 'send', title: 'Send mail' }] } } as never)
})
afterEach(cleanup)

const request = () => ev('write_approval_requested', { approval_id: 7, inputs: { body: 'hello', big: { $blob: 'b1', preview: 'xx', size: 5000 } } })

describe('WriteApprovalDialog', () => {
  it('appears on write_approval_requested and closes on write_approval_decided', async () => {
    render(<WriteApprovalDialog />)
    expect(screen.queryByRole('dialog')).toBeNull()
    await feed(request())
    expect(screen.getByRole('dialog', { name: 'Write approval' })).toHaveTextContent('Send mail')
    expect(screen.getByText('hello')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'load' })).toBeInTheDocument() // a blob input loads on demand
    await feed(ev('write_approval_decided', { approval_id: 7, approved: true, reason: null, via: 'telegram' }))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('two pending writes: one decision leaves the other dialog open and decidable', async () => {
    render(<WriteApprovalDialog />)
    await feed(request())
    await feed(ev('write_approval_requested', { approval_id: 9, inputs: { body: 'second' } }))
    expect(screen.getByText('1 of 2')).toBeInTheDocument()
    await feed(ev('write_approval_decided', { approval_id: 7, approved: false, reason: null, via: 'telegram' }))
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(screen.getByText('second')).toBeInTheDocument()
    expect(screen.queryByText('1 of 2')).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }))
    expect(api.decideWrite).toHaveBeenCalledWith('run-1', 9, true, '')
    expect(useRun.getState().pendingWrites).toEqual([])
  })

  it('Later is per write: both put away leaves no dialog, a card reopens its own, deciding one keeps the other away', async () => {
    render(<WriteApprovalDialog />)
    await feed(request()) // A = 7 on node send
    await feed({ ...ev('write_approval_requested', { approval_id: 9, inputs: { body: 'second' } }), node_id: 'other' })
    await userEvent.click(screen.getByRole('button', { name: 'Later' })) // A away, B shows
    expect(screen.getByText('second')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Later' })) // B away
    expect(screen.queryByRole('dialog')).toBeNull()
    act(() => useApprovals.getState().showWrite(9)) // the card of B's node
    expect(screen.getByText('second')).toBeInTheDocument()
    await feed(ev('write_approval_decided', { approval_id: 9, approved: true, reason: null, via: 'owner' }))
    expect(screen.queryByRole('dialog')).toBeNull() // A stays put away
  })

  it('a decision for another approval leaves the dialog open', async () => {
    render(<WriteApprovalDialog />)
    await feed(request())
    await feed(ev('write_approval_decided', { approval_id: 6, approved: true, reason: null, via: 'owner' }))
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('Approve and Reject post the decision', async () => {
    render(<WriteApprovalDialog />)
    await feed(request())
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }))
    expect(api.decideWrite).toHaveBeenCalledWith('run-1', 7, true, '')
    expect(screen.queryByRole('dialog')).toBeNull()

    await feed(ev('write_approval_requested', { approval_id: 8, inputs: {} }))
    await userEvent.type(screen.getByLabelText('Reason'), 'wrong address')
    await userEvent.click(screen.getByRole('button', { name: 'Reject' }))
    expect(api.decideWrite).toHaveBeenLastCalledWith('run-1', 8, false, 'wrong address')
  })

  it('shows the server refusal and stays open', async () => {
    vi.mocked(api.decideWrite).mockRejectedValue(new Error('approval 7 is not pending'))
    render(<WriteApprovalDialog />)
    await feed(request())
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }))
    expect(await screen.findByText('approval 7 is not pending')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Approve' })).toBeEnabled()
  })

  it('Later puts it away and the node card brings it back', async () => {
    render(<WriteApprovalDialog />)
    await feed(request())
    await userEvent.click(screen.getByRole('button', { name: 'Later' }))
    expect(screen.queryByRole('dialog')).toBeNull()
    act(() => useApprovals.getState().showWrite(7))
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })
})

describe('WriteApprovalDialog config', () => {
  it('shows the node saved config next to its inputs, capped like them', async () => {
    render(<WriteApprovalDialog />)
    await feed(ev('write_approval_requested', {
      approval_id: 11, inputs: { body: 'hello' }, config: { to: 'boss@example.com', note: 'n'.repeat(2000) },
    }))
    const config = screen.getByRole('group', { name: 'Config' })
    expect(config).toHaveTextContent('"to": "boss@example.com"')
    expect(config.textContent!.length).toBeLessThan(700)
    expect(config).toHaveTextContent('…')
  })
})

describe('WriteApprovalDialog network text', () => {
  const asking = (config: Record<string, unknown>) =>
    feed(ev('write_approval_requested', { approval_id: 7, inputs: { body: 'hello' }, config }))

  it('shows network: on and home network: on for a node that asks for both', async () => {
    render(<WriteApprovalDialog />)
    await asking({ network: true, lan: true })
    expect(screen.getByText('network: on')).toBeInTheDocument()
    expect(screen.getByText('home network: on')).toBeInTheDocument()
  })

  it('a library node shows what its spec asks for', async () => {
    useWorkflow.setState({
      workflow: { nodes: [{ id: 'send', type: 'lib:mail@1', title: 'Send mail', config: {} }] },
      registry: [{ name: 'lib:mail@1', library: { network: true, lan: false } }],
    } as never)
    render(<WriteApprovalDialog />)
    await asking({})
    expect(screen.getByText('network: on')).toBeInTheDocument()
    expect(screen.queryByText('home network: on')).toBeNull()
  })

  it('shows neither line for a node without network', async () => {
    render(<WriteApprovalDialog />)
    await asking({ network: false })
    expect(screen.queryByText('network: on')).toBeNull()
    expect(screen.queryByText('home network: on')).toBeNull()
  })
})


describe('WriteApprovalDialog price', () => {
  const quote = { cost_usd: 1.245, lines: ['video_render · 5s', 're-spends on a run that already succeeded', '<b>x</b>'] }

  it('keeps the quote from the event on the pending write', async () => {
    await feed(ev('write_approval_requested', { approval_id: 12, inputs: {}, quote }))
    expect(useRun.getState().pendingWrites[0].quote).toEqual(quote)
  })

  it('shows the price first, rounded to cents, with each line as plain text', async () => {
    render(<WriteApprovalDialog />)
    await feed(ev('write_approval_requested', { approval_id: 12, inputs: { body: 'hello' }, quote }))
    const price = screen.getByText('Price: $1.25 (estimate)')
    expect(screen.getByText('re-spends on a run that already succeeded')).toBeInTheDocument()
    expect(screen.getByText('<b>x</b>')).toBeInTheDocument()
    const block = price.closest('.wa-price') as HTMLElement
    expect(block.querySelector('b')).toBeNull()
    const prompt = screen.getByText(/This node wants to write/)
    expect(block.compareDocumentPosition(prompt) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('shows no price block without a quote', async () => {
    render(<WriteApprovalDialog />)
    await feed(request())
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(screen.queryByText(/Price:/)).toBeNull()
  })
})


describe('WriteApprovalDialog summary', () => {
  const summary = 'Program: /usr/bin/python3. Exposes: port 8590 → this machine. network: off'

  it('shows the summary before the config, as plain text', async () => {
    render(<WriteApprovalDialog />)
    await feed(ev('write_approval_requested', { approval_id: 12, inputs: {}, config: { program: '/usr/bin/python3' }, summary }))
    const line = screen.getByText(summary)
    const config = screen.getByRole('group', { name: 'Config' })
    expect(line.compareDocumentPosition(config) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('shows no summary line without one', async () => {
    render(<WriteApprovalDialog />)
    await feed(request())
    expect(screen.queryByText(/Program:/)).toBeNull()
  })
})
