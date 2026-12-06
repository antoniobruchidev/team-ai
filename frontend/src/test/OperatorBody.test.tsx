import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api/client'
import OperatorBody from '../components/nodes/OperatorBody'
import { KEY_NOTE, NO_OS_USER_NOTE, useOperator } from '../store/operator'
import { initialRunData, useRun } from '../store/run'
import { useWorkflow } from '../store/workflow'
import { useModels } from '../store/models'
import type { OperatorStatus, Workflow } from '../types'

const status = (patch: Partial<OperatorStatus> = {}): OperatorStatus => ({
  agent: 'claude_code',
  model: '',
  has_menus: true,
  mode: 'edit',
  wake_on_run_end: false,
  state: 'stopped',
  pid: null,
  session_id: null,
  started_at: null,
  pending_wakes: 0,
  open_escalations: 0,
  os_user: null,
  runs_as: null,
  cap_usd: 5,
  ...patch,
})
const outputs = [{ name: 'answer', type: 'any', required: false, many: false }]

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { operator: vi.fn(), acknowledge: vi.fn(), operatorModels: vi.fn() } }
})
const realAcknowledge = useOperator.getState().acknowledge
const setMode = vi.fn()
const start = vi.fn()
const emit = vi.fn().mockResolvedValue(true)
const done = vi.fn().mockResolvedValue(true)

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.operator).mockImplementation(async () => useOperator.getState().status as OperatorStatus)
  emit.mockResolvedValue(true)
  vi.mocked(api.operatorModels).mockResolvedValue(['openai/gpt-5.5'])
  useWorkflow.setState({ workflow: { slug: 'wf' } as Workflow })
  useOperator.setState({ status: status(), error: null, errorFromPoll: false, paneOpen: false, setMode, start, stop: vi.fn() })
  useRun.setState({ ...initialRunData(), emit, done })
})

describe('OperatorBody agent choice', () => {
  it('picks OpenCode and a model while stopped', async () => {
    const setAgent = vi.fn().mockResolvedValue(true)
    useOperator.setState({ setAgent })
    const { rerender } = render(<OperatorBody outputs={outputs} />)
    await userEvent.selectOptions(screen.getByLabelText('Agent'), 'opencode')
    expect(setAgent).toHaveBeenLastCalledWith('wf', 'opencode', '', 5)
    act(() => useOperator.setState({ status: status({ agent: 'opencode' }) }))
    rerender(<OperatorBody outputs={outputs} />)
    await userEvent.type(screen.getByLabelText('Model'), 'openai/gpt-5.4-mini{Enter}')
    expect(setAgent).toHaveBeenLastCalledWith('wf', 'opencode', 'openai/gpt-5.4-mini', 5)
  })

  it('saves the model once on blur and not at all when unchanged', async () => {
    const setAgent = vi.fn().mockResolvedValue(true)
    useOperator.setState({ status: status({ agent: 'opencode', model: 'a/b' }), setAgent })
    render(<OperatorBody outputs={outputs} />)
    const model = screen.getByLabelText('Model')
    await userEvent.click(model)
    await userEvent.tab()
    expect(setAgent).not.toHaveBeenCalled()
    await userEvent.type(model, 'c')
    await userEvent.tab()
    expect(setAgent).toHaveBeenCalledTimes(1)
    expect(setAgent).toHaveBeenCalledWith('wf', 'opencode', 'a/bc', 5)
  })

  it('shows a refused save the way a start error shows', async () => {
    useOperator.setState({ status: status({ agent: 'opencode' }) })
    const real = useOperator.getInitialState().setAgent
    useOperator.setState({ setAgent: real })
    const client = await import('../api/client')
    ;(client.api as unknown as Record<string, unknown>).setOperatorAgent = vi
      .fn()
      .mockRejectedValue(new Error('stop the Operator first'))
    render(<OperatorBody outputs={outputs} />)
    await userEvent.type(screen.getByLabelText('Model'), 'x{Enter}')
    expect(await screen.findByText('stop the Operator first')).toBeTruthy()
  })

  it('locks the agent while running and names it in the badge', () => {
    useOperator.setState({ status: status({ state: 'idle', agent: 'opencode', model: 'openai/gpt-5.4-mini', has_menus: false }) })
    render(<OperatorBody outputs={outputs} />)
    expect((screen.getByLabelText('Agent') as HTMLSelectElement).disabled).toBe(true)
    expect(screen.getByText('idle · OpenCode')).toBeTruthy()
  })

  const NOTE = 'This Operator can spend up to its cap per Start through the harness. Set a spending cap at the provider too.'

  it('shows the cap note whenever the agent is OpenCode, and not for the others', () => {
    useOperator.setState({ status: status({ agent: 'opencode' }) })
    const { unmount } = render(<OperatorBody outputs={outputs} />)
    expect(screen.getByText(NOTE)).toBeTruthy()
    expect(KEY_NOTE).toBe(NOTE)
    unmount()
    for (const agent of ['claude_code', 'codex'] as const) {
      useOperator.setState({ status: status({ agent, runs_as: 'harness-operator' }) })
      const r = render(<OperatorBody outputs={outputs} />)
      expect(screen.queryByText(NOTE)).toBeNull()
      r.unmount()
    }
  })

  it('shows the cap field only for OpenCode, with its limits', () => {
    useOperator.setState({ status: status({ agent: 'opencode', cap_usd: 2 }) })
    const { unmount } = render(<OperatorBody outputs={outputs} />)
    const cap = screen.getByLabelText('Cap per Start ($)') as HTMLInputElement
    expect(cap.type).toBe('number')
    expect(cap.min).toBe('0')
    expect(cap.step).toBe('0.5')
    expect(cap.value).toBe('2')
    unmount()
    for (const agent of ['claude_code', 'codex'] as const) {
      useOperator.setState({ status: status({ agent }) })
      const r = render(<OperatorBody outputs={outputs} />)
      expect(screen.queryByLabelText('Cap per Start ($)')).toBeNull()
      r.unmount()
    }
  })

  it('saves a typed cap on Enter and on blur, and an empty one as null', async () => {
    const setAgent = vi.fn().mockResolvedValue(true)
    useOperator.setState({ status: status({ agent: 'opencode', model: 'a/b' }), setAgent })
    render(<OperatorBody outputs={outputs} />)
    const cap = screen.getByLabelText('Cap per Start ($)')
    await userEvent.clear(cap)
    await userEvent.type(cap, '2.5{Enter}')
    expect(setAgent).toHaveBeenLastCalledWith('wf', 'opencode', 'a/b', 2.5)
    await userEvent.clear(cap)
    await userEvent.type(cap, '3')
    await userEvent.tab()
    expect(setAgent).toHaveBeenLastCalledWith('wf', 'opencode', 'a/b', 3)
    await userEvent.clear(cap)
    await userEvent.tab()
    expect(setAgent).toHaveBeenLastCalledWith('wf', 'opencode', 'a/b', null)
  })

  const CAP_ERR = 'Enter a number of dollars, 0 or more; leave it empty for no cap.'

  it('refuses unparsable input instead of saving it as no cap', async () => {
    const setAgent = vi.fn().mockResolvedValue(true)
    useOperator.setState({ status: status({ agent: 'opencode' }), setAgent })
    render(<OperatorBody outputs={outputs} />)
    const cap = screen.getByLabelText('Cap per Start ($)')
    // A number input reports value '' for text it cannot parse, with validity.badInput set.
    Object.defineProperty(cap, 'validity', { value: { badInput: true }, configurable: true })
    await userEvent.clear(cap)
    await userEvent.keyboard('{Enter}')
    expect(setAgent).not.toHaveBeenCalled()
    expect(cap).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByText(CAP_ERR)).toBeTruthy()
    // A real clear (no badInput) is still null, and the message goes away.
    Object.defineProperty(cap, 'validity', { value: { badInput: false }, configurable: true })
    await userEvent.keyboard('{Enter}')
    expect(setAgent).toHaveBeenLastCalledWith('wf', 'opencode', '', null)
    expect(screen.queryByText(CAP_ERR)).toBeNull()
    expect(cap).not.toHaveAttribute('aria-invalid')
  })

  it('refuses a negative cap with a message, and sends 0', async () => {
    const setAgent = vi.fn().mockResolvedValue(true)
    useOperator.setState({ status: status({ agent: 'opencode' }), setAgent })
    render(<OperatorBody outputs={outputs} />)
    const cap = screen.getByLabelText('Cap per Start ($)')
    await userEvent.clear(cap)
    await userEvent.type(cap, '-1{Enter}')
    expect(setAgent).not.toHaveBeenCalled()
    expect(cap).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByText(CAP_ERR)).toBeTruthy()
    await userEvent.clear(cap)
    expect(screen.queryByText(CAP_ERR)).toBeNull()
    await userEvent.type(cap, '0{Enter}')
    expect(setAgent).toHaveBeenCalledTimes(1)
    expect(setAgent).toHaveBeenLastCalledWith('wf', 'opencode', '', 0)
    expect(cap).not.toHaveAttribute('aria-invalid')
  })

  it('does not save an unchanged cap', async () => {
    const setAgent = vi.fn().mockResolvedValue(true)
    useOperator.setState({ status: status({ agent: 'opencode' }), setAgent })
    render(<OperatorBody outputs={outputs} />)
    await userEvent.click(screen.getByLabelText('Cap per Start ($)'))
    await userEvent.tab()
    expect(setAgent).not.toHaveBeenCalled()
  })

  it('disables the cap while running', () => {
    useOperator.setState({ status: status({ agent: 'opencode', state: 'idle' }) })
    render(<OperatorBody outputs={outputs} />)
    expect((screen.getByLabelText('Cap per Start ($)') as HTMLInputElement).disabled).toBe(true)
  })

  it('sends a cleared (null) cap with an agent switch and a model save', async () => {
    const setAgent = vi.fn().mockResolvedValue(true)
    useOperator.setState({ status: status({ agent: 'opencode', model: 'a/b', cap_usd: null }), setAgent })
    render(<OperatorBody outputs={outputs} />)
    expect((screen.getByLabelText('Cap per Start ($)') as HTMLInputElement).value).toBe('')
    await userEvent.selectOptions(screen.getByLabelText('Agent'), 'codex')
    expect(setAgent).toHaveBeenLastCalledWith('wf', 'codex', '', null)
    await userEvent.type(screen.getByLabelText('Model'), 'c{Enter}')
    expect(setAgent).toHaveBeenLastCalledWith('wf', 'opencode', 'a/bc', null)
  })

  it('treats a missing cap from an older backend as 5', async () => {
    const setAgent = vi.fn().mockResolvedValue(true)
    const old = status({ agent: 'opencode', model: 'a/b' }) as Partial<OperatorStatus>
    delete old.cap_usd
    useOperator.setState({ status: old as OperatorStatus, setAgent })
    render(<OperatorBody outputs={outputs} />)
    await userEvent.type(screen.getByLabelText('Model'), 'c{Enter}')
    expect(setAgent).toHaveBeenLastCalledWith('wf', 'opencode', 'a/bc', 5)
  })
})

describe('OperatorBody', () => {
  it('shows Owner being paged and Acknowledge only with open escalations', async () => {
    const acknowledge = vi.fn()
    useOperator.setState({ status: status({ open_escalations: 2 }), acknowledge })
    const { unmount } = render(<OperatorBody outputs={outputs} />)
    expect(screen.getByText('Owner being paged (2)')).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: 'Acknowledge' }))
    expect(acknowledge).toHaveBeenCalledWith('wf')
    unmount()
    useOperator.setState({ status: status() })
    render(<OperatorBody outputs={outputs} />)
    expect(screen.queryByText(/Owner being paged/)).toBeNull()
    expect(screen.queryByRole('button', { name: 'Acknowledge' })).toBeNull()
  })

  it('disables Acknowledge while the request is in flight', async () => {
    let resolve!: () => void
    const acknowledge = vi.fn(() => new Promise<void>((r) => (resolve = r)))
    useOperator.setState({ status: status({ open_escalations: 1 }), acknowledge })
    render(<OperatorBody outputs={outputs} />)
    const btn = screen.getByRole('button', { name: 'Acknowledge' })
    await userEvent.click(btn)
    expect((btn as HTMLButtonElement).disabled).toBe(true)
    await userEvent.click(btn)
    expect(acknowledge).toHaveBeenCalledTimes(1)
    await act(async () => resolve())
    expect((btn as HTMLButtonElement).disabled).toBe(false)
  })

  it('shows the store error when acknowledging fails', async () => {
    vi.mocked(api.acknowledge).mockRejectedValue(new Error('nope'))
    useOperator.setState({ status: status({ open_escalations: 1 }), acknowledge: realAcknowledge })
    render(<OperatorBody outputs={outputs} />)
    await userEvent.click(screen.getByRole('button', { name: 'Acknowledge' }))
    expect(await screen.findByText('nope')).toBeTruthy()
  })

  it('shows the OS-user sentence when the operator has its own user', () => {
    useOperator.setState({ status: status({ os_user: 'harness-operator' }) })
    render(<OperatorBody outputs={outputs} />)
    expect(screen.getByText('Runs as harness-operator: it cannot read your token files or the workflows directory. In edit it can still run code nodes, which run as you.')).toBeTruthy()
  })

  it('offers Start operator when stopped', async () => {
    render(<OperatorBody outputs={outputs} />)
    expect(screen.getByText('stopped')).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: 'Start operator' }))
    expect(start).toHaveBeenCalledWith('wf')
  })

  it('shows Stop operator and the state when running', () => {
    useOperator.setState({ status: status({ state: 'busy' }) })
    render(<OperatorBody outputs={outputs} />)
    expect(screen.getByText('busy · Claude Code')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Stop operator' })).toBeTruthy()
  })

  it('says a disconnected operator cannot be woken and offers Stop', () => {
    useOperator.setState({ status: status({ state: 'disconnected' }) })
    render(<OperatorBody outputs={outputs} />)
    expect(screen.getByText('disconnected · Claude Code')).toBeTruthy()
    expect(screen.getByText(/wakes cannot reach it/)).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Stop operator' })).toBeTruthy()
  })

  it('mode switch marks the current mode and calls setMode', async () => {
    render(<OperatorBody outputs={outputs} />)
    expect(screen.getByRole('button', { name: 'edit' }).getAttribute('aria-pressed')).toBe('true')
    expect(screen.getByText('Operator may change and run the graph.')).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: 'monitor' }))
    expect(setMode).toHaveBeenCalledWith('wf', 'monitor')
  })

  it('names the OS user a Start would run as while the Operator is stopped', () => {
    useOperator.setState({ status: status({ runs_as: 'harness-operator' }) })
    render(<OperatorBody outputs={outputs} />)
    expect(screen.getByText(/^Runs as harness-operator: /)).toBeTruthy()
  })

  it('points at the setup when the Operator has no OS user', () => {
    render(<OperatorBody outputs={outputs} />)
    expect(screen.getByText(NO_OS_USER_NOTE)).toBeTruthy()
  })

  it('describes monitor mode and shows pending wakes', () => {
    useOperator.setState({ status: status({ mode: 'monitor', pending_wakes: 2 }) })
    render(<OperatorBody outputs={outputs} />)
    expect(screen.getByText('Operator may only watch and report.')).toBeTruthy()
    expect(screen.getByText('pending wakes: 2')).toBeTruthy()
  })

  it('Open terminal toggles the pane', async () => {
    render(<OperatorBody outputs={outputs} />)
    await userEvent.click(screen.getByRole('button', { name: 'Open terminal' }))
    expect(useOperator.getState().paneOpen).toBe(true)
  })

  it('answers an open wake with Emit and ends it with Done', async () => {
    useRun.setState({ openWakes: [{ port: 'question', iteration: 1, value: 'ok?' }] })
    render(<OperatorBody outputs={outputs} />)
    expect(screen.getByText('question · 1')).toBeTruthy()
    await userEvent.type(screen.getByLabelText('answer'), 'yes')
    await userEvent.click(screen.getByRole('button', { name: 'Emit answer' }))
    expect(emit).toHaveBeenCalledWith('answer', 'yes')
    await userEvent.click(screen.getByRole('button', { name: 'Done' }))
    expect(done).toHaveBeenCalled()
  })

  it('keeps the draft when the emit fails', async () => {
    emit.mockResolvedValue(false)
    useRun.setState({ openWakes: [{ port: 'question', iteration: 1, value: 'ok?' }] })
    render(<OperatorBody outputs={outputs} />)
    await userEvent.type(screen.getByLabelText('answer'), 'yes')
    await userEvent.click(screen.getByRole('button', { name: 'Emit answer' }))
    expect((screen.getByLabelText('answer') as HTMLInputElement).value).toBe('yes')
  })

  it('clears the draft after a successful emit', async () => {
    useRun.setState({ openWakes: [{ port: 'question', iteration: 1, value: 'ok?' }] })
    render(<OperatorBody outputs={outputs} />)
    await userEvent.type(screen.getByLabelText('answer'), 'yes')
    await userEvent.click(screen.getByRole('button', { name: 'Emit answer' }))
    expect((screen.getByLabelText('answer') as HTMLInputElement).value).toBe('')
  })

  it('keeps inputs in monitor mode with an owner caption', () => {
    useOperator.setState({ status: status({ mode: 'monitor' }) })
    useRun.setState({ openWakes: [{ port: 'q', iteration: 1, value: null }] })
    render(<OperatorBody outputs={outputs} />)
    expect(screen.getByText('Answering as owner')).toBeTruthy()
    expect(screen.getByLabelText('answer')).toBeTruthy()
  })

  it('shows no wake controls without open wakes', () => {
    render(<OperatorBody outputs={outputs} />)
    expect(screen.queryByRole('button', { name: 'Done' })).toBeNull()
  })
})

describe('OperatorBody with Codex', () => {
  it('does not carry an OpenCode model over to Codex', async () => {
    const setAgent = vi.fn().mockResolvedValue(true)
    useOperator.setState({ setAgent, status: status({ agent: 'opencode', model: 'openai/gpt-5.5' }) })
    render(<OperatorBody outputs={outputs} />)
    await userEvent.selectOptions(screen.getByLabelText('Agent'), 'codex')
    expect(setAgent).toHaveBeenLastCalledWith('wf', 'codex', '', 5)
  })

  it('offers three agents and picks Codex', async () => {
    const setAgent = vi.fn().mockResolvedValue(true)
    useOperator.setState({ setAgent })
    render(<OperatorBody outputs={outputs} />)
    const options = screen.getByLabelText('Agent').querySelectorAll('option')
    expect([...options].map((o) => o.textContent)).toEqual(['Claude Code', 'OpenCode', 'Codex'])
    await userEvent.selectOptions(screen.getByLabelText('Agent'), 'codex')
    expect(setAgent).toHaveBeenLastCalledWith('wf', 'codex', '', 5)
  })

  it('shows a Model field with a Codex placeholder, no suggestions, no key note', () => {
    useOperator.setState({ status: status({ agent: 'codex', os_user: 'harness-operator' }) })
    const { container } = render(<OperatorBody outputs={outputs} />)
    expect(screen.getByLabelText('Model')).toHaveAttribute('placeholder', 'Codex default')
    expect(container.querySelector('datalist')).toBeNull()
    expect(screen.getByLabelText('Model')).not.toHaveAttribute('list')
    expect(api.operatorModels).not.toHaveBeenCalled()
    expect(screen.queryByText(KEY_NOTE)).toBeNull()
  })

  it('suggestions are fetched again when the Settings catalog changes', async () => {
    useOperator.setState({ status: status({ agent: 'opencode' }) })
    render(<OperatorBody outputs={outputs} />)
    await waitFor(() => expect(api.operatorModels).toHaveBeenCalledTimes(1))
    act(() => useModels.setState({ data: { providers: [], models: [], errors: { shared: null, local: null } } }))
    await waitFor(() => expect(api.operatorModels).toHaveBeenCalledTimes(2))
  })

  it('labels the running badge', () => {
    useOperator.setState({ status: status({ agent: 'codex', state: 'idle' }) })
    render(<OperatorBody outputs={outputs} />)
    expect(screen.getByText('idle · Codex')).toBeInTheDocument()
  })

  it('keeps Claude Code without a Model field', () => {
    render(<OperatorBody outputs={outputs} />)
    expect(screen.queryByLabelText('Model')).toBeNull()
  })
})

describe('OperatorBody model details', () => {
  const seed = () =>
    useModels.setState({
      data: {
        providers: [{ name: 'openai', kind: 'openai_compat', base_url: null, api_key_env: null, source: 'shared', local: false, key: 'saved' }],
        models: [
          { provider: 'openai', id: 'org/raw', input_per_m: null, output_per_m: null, cache_write_per_m: null, cache_read_per_m: null, per_image: null, per_input_image: null, per_second: null, source: 'shared', shadows_shared: false, priced: false, free: false },
        ],
        errors: { shared: null, local: null },
      },
    })

  it('OpenCode model shows its details below the field', () => {
    seed()
    useOperator.setState({ status: status({ agent: 'opencode', model: 'openai/org/raw' }) })
    render(<OperatorBody outputs={outputs} />)
    expect(screen.getByText(/No price for this model/)).toBeInTheDocument()
    for (const i of screen.getAllByLabelText(/^(Input|Output|Cache)/)) expect(i).not.toBeDisabled()
  })

  it('details are locked while running', () => {
    seed()
    useOperator.setState({ status: status({ agent: 'opencode', model: 'openai/org/raw', state: 'idle' }) })
    render(<OperatorBody outputs={outputs} />)
    for (const i of screen.getAllByLabelText(/^(Input|Output|Cache)/)) expect(i).toBeDisabled()
  })
})
