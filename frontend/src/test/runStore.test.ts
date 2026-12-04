import { afterEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { run: vi.fn(), runs: vi.fn(), provideInput: vi.fn(), emit: vi.fn(), done: vi.fn(), applyToRun: vi.fn() } }
})
vi.mock('../api/ws', () => ({ connectRun: vi.fn(() => ({ close: vi.fn() })) }))

import { ApiError, api } from '../api/client'
import { connectRun, type CloseReason } from '../api/ws'
import { applyEvent, costByNode, initialRunData, lastNodeRow, useRun, type RunData } from '../store/run'
import type { EventType, RunEvent, RunRecord, RunStatus } from '../types'

const titleFor = (id: string) => ({ draft: 'Draft', ask: 'Human input' })[id] ?? id

let seq = 0
const T0 = 1_760_000_000
function ev(type: EventType, nodeId: string | null, iteration: number | null, payload: Record<string, unknown> = {}, ts?: number): RunEvent {
  seq += 1
  return { seq, run_id: 'run-abc123', ts: ts ?? T0 + seq, type, node_id: nodeId, iteration, payload }
}

function play(...events: RunEvent[]): RunData {
  return events.reduce((s, e) => applyEvent(s, e, titleFor), initialRunData())
}

describe('applyEvent', () => {
  it('node_started sets running and iteration', () => {
    const s = play(ev('run_started', null, null), ev('node_started', 'draft', 2, { inputs: { goal: 'x' } }))
    expect(s.status).toBe('running')
    expect(s.nodes.draft).toMatchObject({ status: 'running', iteration: 2, chunks: '' })
    expect(s.nodes.draft.preview).toBeUndefined()
  })

  it('node_chunk appends preview', () => {
    const s = play(
      ev('node_started', 'draft', 1),
      ev('node_chunk', 'draft', 1, { text: 'Hello, ' }),
      ev('node_chunk', 'draft', 1, { text: 'world' }),
    )
    expect(s.nodes.draft.chunks).toBe('Hello, world')
    expect(s.nodes.draft.preview).toBe('Hello, world')
    const long = play(ev('node_started', 'draft', 1), ev('node_chunk', 'draft', 1, { text: 'a'.repeat(150) + 'b'.repeat(50) }))
    expect(long.nodes.draft.preview).toHaveLength(160)
    expect(long.nodes.draft.preview?.endsWith('b'.repeat(50))).toBe(true)
  })

  it('node_chunk with reset clears chunks', () => {
    const s = play(
      ev('node_started', 'draft', 1),
      ev('node_chunk', 'draft', 1, { text: 'first try' }),
      ev('node_chunk', 'draft', 1, { text: '', reset: true }),
      ev('node_chunk', 'draft', 1, { text: 'second' }),
    )
    expect(s.nodes.draft.chunks).toBe('second')
    expect(s.nodes.draft.preview).toBe('second')
  })

  it('node_finished sets done, duration and timeline row', () => {
    const s = play(
      ev('node_started', 'draft', 3, {}, T0 + 10),
      ev('node_finished', 'draft', 3, { outputs: { text: 'final draft' } }, T0 + 12.5),
    )
    expect(s.nodes.draft).toMatchObject({ status: 'done', iteration: 3, durationMs: 2500, preview: 'final draft' })
    expect(s.outputs.draft[3]).toEqual({ text: 'final draft' })
    expect(s.timeline).toEqual([
      { nodeId: 'draft', title: 'Draft', iteration: 3, status: 'done', durationMs: 2500 },
    ])
  })

  it('node_failed sets failed with error', () => {
    const s = play(ev('node_started', 'draft', 1, {}, T0 + 1), ev('node_failed', 'draft', 1, { error: 'boom' }, T0 + 2))
    expect(s.nodes.draft).toMatchObject({ status: 'failed', error: 'boom', durationMs: 1000 })
    expect(s.timeline).toHaveLength(1)
    expect(s.timeline[0]).toMatchObject({ nodeId: 'draft', status: 'failed', note: 'boom' })
  })

  it('node_waiting_input adds a pending input', () => {
    const schema = { type: 'string' }
    const waiting = play(ev('node_started', 'ask', 1), ev('node_waiting_input', 'ask', 1, { prompt: 'Approve?', schema }))
    expect(waiting.nodes.ask.status).toBe('waiting')
    expect(waiting.pendingInputs).toEqual([{ nodeId: 'ask', iteration: 1, prompt: 'Approve?', schema }])
    const resumed = applyEvent(waiting, ev('node_input_received', 'ask', 1, { value: 'ok' }), titleFor)
    expect(resumed.pendingInputs).toEqual([])
    expect(resumed.nodes.ask.status).toBe('running')
  })

  it('two nodes waiting at once keep both inputs until each is answered', () => {
    const schema = { type: 'string', enum: ['keep', 'redo'] }
    const both = play(
      ev('node_started', 'a', 1),
      ev('node_waiting_input', 'a', 1, { prompt: 'A?', schema }),
      ev('node_started', 'b', 1),
      ev('node_waiting_input', 'b', 1, { prompt: 'B?', schema }),
    )
    expect(both.pendingInputs.map((w) => w.nodeId)).toEqual(['a', 'b'])
    const afterB = applyEvent(both, ev('node_input_received', 'b', 1, { value: 'keep' }), titleFor)
    expect(afterB.pendingInputs.map((w) => w.nodeId)).toEqual(['a'])
    expect(afterB.nodes.a.status).toBe('waiting')
  })

  it('usage accumulates cost', () => {
    const usage = { tokens_in: 100, tokens_out: 20, model: 'fake', cost: 0.01 }
    const s = play(
      ev('node_started', 'draft', 1),
      ev('usage', 'draft', 1, usage),
      ev('usage', 'draft', 1, { ...usage, cost: 0.02 }),
      ev('node_finished', 'draft', 1, { outputs: { text: 'x' } }),
      ev('usage', 'draft', 1, { ...usage, cost: 0.005 }),
    )
    expect(s.cost).toBeCloseTo(0.035)
    expect(s.tokensIn).toBe(300)
    expect(s.tokensOut).toBe(60)
    expect(s.timeline[0].cost).toBeCloseTo(0.035)
    expect(s.timeline[0].tokens).toBe(360)
  })

  it('service usage adds up per node and service, and warn logs collect once per node', () => {
    const spend = (q: number, cost: number) => ({ tokens_in: 0, tokens_out: 0, model: null, service: 'pdf-parse', quantity: q, cost })
    const s = play(
      ev('node_started', 'pdf', 1),
      ev('usage', 'pdf', 1, spend(300, 0.45)),
      ev('log', 'pdf', 1, { level: 'warn', message: 'speech: no price; counted as $0' }),
      ev('node_finished', 'pdf', 1, { outputs: {} }),
      ev('node_started', 'pdf', 2),
      ev('usage', 'pdf', 2, spend(40, 0.06)),
      ev('usage', 'pdf', 2, { tokens_in: 0, tokens_out: 0, model: null, service: 'speech', quantity: 2, cost: 0 }),
      ev('log', 'pdf', 2, { level: 'warn', message: 'speech: no price; counted as $0' }),
      ev('log', 'pdf', 2, { level: 'info', message: 'not a warning' }),
      ev('usage', 'draft', 1, { tokens_in: 5, tokens_out: 5, model: 'fake', cost: 0.01 }),
    )
    expect(s.services.pdf['pdf-parse'].quantity).toBe(340)
    expect(s.services.pdf['pdf-parse'].cost).toBeCloseTo(0.51)
    expect(s.services.pdf.speech).toEqual({ quantity: 2, cost: 0 })
    expect(s.services.draft).toBeUndefined()
    expect(s.warnings).toEqual({ pdf: ['speech: no price; counted as $0'] })
    expect(s.cost).toBeCloseTo(0.52)
  })

  it('run_finished sets status', () => {
    const s = play(ev('run_started', null, null), ev('run_finished', null, null, { status: 'completed' }))
    expect(s.status).toBe('completed')
  })

  it('guard, notify and acknowledge events add timeline rows', () => {
    const s = play(
      ev('guard_tripped', null, null, { rule: 'r', message: 'stop-loss', expression: 'cost > 5', values: {}, count: 1, window_s: 0 }),
      ev('notified', null, null, { escalation_id: 'e1', text: 't', escalate: true }),
      ev('notified', null, null, { message_id: 3, text: 't', escalate: false }),
      ev('acknowledged', null, null, { escalation_id: 'e1', via: 'telegram' }),
    )
    expect(s.timeline.map((r) => r.note)).toEqual([
      'Guard tripped: stop-loss',
      'Owner paged',
      'Owner notified',
      'Owner acknowledged via telegram',
    ])
  })

  it('a page the reviewer closed reads Closed by the reviewer', () => {
    const s = play(ev('acknowledged', null, null, { escalation_id: 'e1', via: 'super' }))
    expect(s.timeline.map((r) => r.note)).toEqual(['Closed by the reviewer'])
  })

  it('node_input_received shows who answered', () => {
    const by = (p: Record<string, unknown>) => play(ev('node_waiting_input', 'ask', 1, { prompt: 'p' }), ev('node_input_received', 'ask', 1, { value: 'x', ...p }))
    expect(by({ by: 'operator' }).timeline.at(-1)?.note).toBe('input received · answered by operator')
    expect(by({ by: 'telegram', message_id: 4 }).timeline.at(-1)?.note).toBe('input received · answered by owner via Telegram')
    expect(by({ by: 'owner' }).timeline).toEqual([])
  })

  it('note rows never share a key with a real node named operator', () => {
    const s = play(
      ev('operator_woken', 'operator', 1, { port: 'q' }),
      ev('notified', null, null, { escalate: true }),
      ev('run_finished', null, null, { status: 'stopped', reason: 'guard:x' }),
    )
    const notes = s.timeline.filter((r) => r.note === 'Owner paged' || r.note === 'stopped · guard:x')
    expect(notes).toHaveLength(2)
    for (const r of notes) expect(r.nodeId).not.toBe('operator')
  })

  it('note rows are marked and left out of the cost tab and the inspector', () => {
    const s = play(
      ev('node_started', 'ask', 1),
      ev('node_finished', 'ask', 1, { outputs: { value: 'x' } }),
      ev('node_waiting_input', 'ask', 2, { prompt: 'p' }),
      ev('node_input_received', 'ask', 2, { value: 'y', by: 'telegram', message_id: 4 }),
      ev('notified', null, null, { escalate: true }),
      ev('run_finished', null, null, { status: 'stopped', reason: 'guard:x' }),
    )
    expect(s.timeline.map((r) => r.kind)).toEqual([undefined, 'note', 'note', 'note'])
    // The note row carries the real Human input id; the inspector still shows the node's own row.
    expect(s.timeline[1].nodeId).toBe('ask')
    expect(lastNodeRow(s.timeline, 'ask')).toBe(s.timeline[0])
    expect(costByNode(s.timeline)).toEqual([['ask', { title: 'Human input', runs: 1, cost: 0, tokens: 0 }]])
  })

  it('usage never lands on a note row', () => {
    const s = play(
      ev('node_waiting_input', 'ask', 1, { prompt: 'p' }),
      ev('node_input_received', 'ask', 1, { value: 'y', by: 'operator' }),
      ev('usage', 'ask', 1, { cost: 0.5, tokens_in: 1, tokens_out: 1 }),
    )
    expect(s.timeline[0]).not.toHaveProperty('cost')
  })

  it('run_finished with a reason adds a row showing it', () => {
    const s = play(ev('run_finished', null, null, { status: 'stopped', reason: 'guard:stop-loss' }))
    expect(s.status).toBe('stopped')
    expect(s.timeline.at(-1)?.note).toBe('stopped · guard:stop-loss')
    expect(play(ev('run_finished', null, null, { status: 'completed' })).timeline).toEqual([])
  })

  it('run_finished idles nodes still running', () => {
    const stopped = play(
      ev('node_started', 'draft', 1),
      ev('node_started', 'ask', 1),
      ev('node_waiting_input', 'ask', 1, { prompt: 'p', schema: { type: 'string' } }),
      ev('run_finished', null, null, { status: 'stopped' }),
    )
    expect(stopped.status).toBe('stopped')
    expect(stopped.nodes.draft.status).toBe('idle')
    expect(stopped.nodes.ask.status).toBe('idle')
    expect(stopped.pendingInputs).toEqual([])
    const failed = play(ev('node_started', 'draft', 1), ev('run_finished', null, null, { status: 'failed', error: 'x' }))
    expect(failed.nodes.draft.status).toBe('failed')
  })
})

function record(status: RunStatus): RunRecord {
  return {
    id: 'run-abc123', workflow_slug: 'w', parent_run_id: null, status, started_at: T0, finished_at: null,
    goal_result: null, cost: 0, tokens_in: 0, tokens_out: 0,
    workflow_snapshot: { version: 1, name: 'W', slug: 'w', nodes: [], edges: [], settings: { concurrency: 1, max_iterations_per_node: 5 }, revision: 0 },
  }
}

describe('useRun store', () => {
  afterEach(() => {
    useRun.getState().detach()
    vi.clearAllMocks()
  })

  it('onClose gave_up marks connection stale and refreshes', async () => {
    const run = vi.mocked(api.run)
    run.mockResolvedValueOnce({ run: record('running'), events: [ev('run_started', null, null), ev('node_started', 'draft', 1)] })
    await useRun.getState().attach('run-abc123', titleFor)
    expect(useRun.getState().connection).toBe('live')
    expect(useRun.getState().nodes.draft.status).toBe('running')

    run.mockResolvedValueOnce({ run: record('interrupted'), events: [] })
    const onClose = vi.mocked(connectRun).mock.calls[0][3] as (r: CloseReason) => void
    onClose('gave_up')
    await vi.waitFor(() => expect(useRun.getState().status).toBe('interrupted'))

    const s = useRun.getState()
    expect(s.connection).toBe('stale')
    expect(s.error).toMatch(/lost connection/i)
    expect(s.nodes.draft.status).toBe('idle')
    expect(run).toHaveBeenCalledTimes(2)
  })

  it('reload refetches a finished run so events stored after its end show up', async () => {
    const run = vi.mocked(api.run)
    run.mockResolvedValueOnce({ run: record('stopped'), events: [ev('run_finished', null, null, { status: 'stopped', reason: 'guard:x' })] })
    await useRun.getState().attach('run-abc123', titleFor)
    run.mockResolvedValueOnce({
      run: record('stopped'),
      events: [ev('run_finished', null, null, { status: 'stopped', reason: 'guard:x' }), ev('acknowledged', null, null, { via: 'canvas' })],
    })
    await useRun.getState().reload()
    expect(run).toHaveBeenLastCalledWith('run-abc123')
    expect(useRun.getState().timeline.at(-1)?.note).toBe('Owner acknowledged via canvas')
  })

  it('reload leaves a live run to its stream', async () => {
    const run = vi.mocked(api.run)
    run.mockResolvedValueOnce({ run: record('running'), events: [ev('run_started', null, null)] })
    await useRun.getState().attach('run-abc123', titleFor)
    await useRun.getState().reload()
    expect(run).toHaveBeenCalledTimes(1)
  })

  it('follow attaches to a newer live run once the attached run is finished', async () => {
    const run = vi.mocked(api.run)
    run.mockResolvedValueOnce({ run: record('completed'), events: [ev('run_finished', null, null, { status: 'completed' })] })
    await useRun.getState().attach('run-abc123', titleFor)
    vi.mocked(api.runs).mockResolvedValueOnce([{ ...record('waiting'), id: 'run-new' }, record('completed')])
    run.mockResolvedValueOnce({ run: { ...record('waiting'), id: 'run-new' }, events: [ev('run_started', null, null)] })
    await useRun.getState().follow('w')
    expect(useRun.getState().run?.id).toBe('run-new')
  })

  it('follow does not leave a live run', async () => {
    const run = vi.mocked(api.run)
    run.mockResolvedValueOnce({ run: record('running'), events: [ev('run_started', null, null)] })
    await useRun.getState().attach('run-abc123', titleFor)
    vi.mocked(api.runs).mockResolvedValueOnce([{ ...record('waiting'), id: 'run-new' }, record('running')])
    await useRun.getState().follow('w')
    expect(useRun.getState().run?.id).toBe('run-abc123')
  })

  it('late provideInput success does not clear a newer pendingInput', async () => {
    let resolve!: (v: Record<string, never>) => void
    vi.mocked(api.provideInput).mockReturnValueOnce(new Promise((r) => (resolve = r)))
    const first = play(
      ev('run_started', null, null),
      ev('node_started', 'ask', 1),
      ev('node_waiting_input', 'ask', 1, { prompt: 'Round 1?', schema: { type: 'string' } }),
    )
    useRun.setState({ ...first, run: record('waiting') })

    const submit = useRun.getState().provideInput('ask', 'ok')
    // Before the POST returns, the node accepts the value, loops, and asks again.
    for (const e of [
      ev('node_input_received', 'ask', 1, { value: 'ok' }),
      ev('node_finished', 'ask', 1, { outputs: { value: 'ok' } }),
      ev('node_started', 'ask', 2),
      ev('node_waiting_input', 'ask', 2, { prompt: 'Round 2?', schema: { type: 'string' } }),
    ]) {
      useRun.setState((s) => applyEvent(s, e, titleFor))
    }
    resolve({})
    await submit

    expect(api.provideInput).toHaveBeenCalledWith('run-abc123', 'ask', 'ok')
    expect(useRun.getState().pendingInputs).toMatchObject([{ nodeId: 'ask', iteration: 2, prompt: 'Round 2?' }])
  })
})

describe('operator events', () => {
  it('operator_woken opens a wake and the node waits; operator_done clears', () => {
    let s = play(ev('operator_woken', 'operator', 2, { port: 'question', value: 'hi' }))
    expect(s.openWakes).toEqual([{ port: 'question', iteration: 2, value: 'hi' }])
    expect(s.nodes.operator.status).toBe('waiting')
    expect(s.timeline.at(-1)).toMatchObject({ nodeId: 'operator', status: 'done', note: 'woke on question' })
    s = applyEvent(s, ev('operator_done', 'operator', 2), titleFor)
    expect(s.openWakes).toEqual([])
    expect(s.nodes.operator.status).toBe('idle')
    expect(s.timeline.at(-1)?.note).toBe('done')
  })

  it('operator_emitted clears wakes and notes the port', () => {
    const s = play(
      ev('operator_woken', 'operator', 1, { port: 'q', value: 1 }),
      ev('operator_emitted', 'operator', 1, { port: 'answer', value: 'x' }),
    )
    expect(s.openWakes).toEqual([])
    expect(s.nodes.operator.status).toBe('idle')
    expect(s.timeline.at(-1)?.note).toBe('emitted answer')
  })

  it('an answer clears only the wakes up to its iteration', () => {
    let s = play(
      ev('operator_woken', 'operator', 1, { port: 'q', value: 1 }),
      ev('operator_woken', 'operator', 2, { port: 'q', value: 2 }),
      ev('operator_emitted', 'operator', 1, { port: 'answer', value: 'x' }),
    )
    expect(s.openWakes).toEqual([{ port: 'q', iteration: 2, value: 2 }])
    expect(s.nodes.operator.status).toBe('waiting')
    s = applyEvent(s, ev('operator_done', 'operator', 2), titleFor)
    expect(s.openWakes).toEqual([])
    expect(s.nodes.operator.status).toBe('idle')
  })

  it('run_finished clears open wakes', () => {
    const s = play(ev('operator_woken', 'operator', 1, { port: 'q', value: 1 }), ev('run_finished', null, null, { status: 'stopped' }))
    expect(s.openWakes).toEqual([])
  })

  it('workflow_applied adds a timeline row', () => {
    const s = play(ev('workflow_applied', null, null, { revision: 4, by: 'operator' }))
    expect(s.timeline.at(-1)).toMatchObject({ status: 'done', note: 'graph applied (rev 4)' })
  })

  it('emit and done call the api with the attached run id', async () => {
    useRun.setState({ run: { id: 'run-abc123' } as RunRecord })
    await useRun.getState().emit('answer', 'yes')
    expect(api.emit).toHaveBeenCalledWith('run-abc123', 'answer', 'yes', undefined)
    await useRun.getState().done()
    expect(api.done).toHaveBeenCalledWith('run-abc123', undefined)
  })

  it('workflow_applied updates the run snapshot revision', () => {
    const run = { id: 'run-abc123', workflow_snapshot: { revision: 1 } } as RunRecord
    const s = applyEvent({ ...initialRunData(), run }, ev('workflow_applied', null, null, { revision: 4, by: 'operator' }), titleFor)
    expect(s.run?.workflow_snapshot.revision).toBe(4)
  })

  it('apply calls the api with the run id', async () => {
    vi.mocked(api.applyToRun).mockResolvedValue({ revision: 3 })
    useRun.setState({ run: { id: 'run-abc123' } as RunRecord, error: null })
    await useRun.getState().apply()
    expect(api.applyToRun).toHaveBeenCalledWith('run-abc123')
    expect(useRun.getState().error).toBeNull()
  })

  it('apply puts a failure in error', async () => {
    vi.mocked(api.applyToRun).mockRejectedValue(new Error('graph has errors'))
    useRun.setState({ run: { id: 'run-abc123' } as RunRecord, error: null })
    await useRun.getState().apply()
    expect(useRun.getState().error).toBe('graph has errors')
  })

  it('a refused apply names the validation errors', async () => {
    const issue = (level: string, message: string) => ({ level, message, node_id: null, edge_id: null })
    vi.mocked(api.applyToRun).mockRejectedValue(
      new ApiError(400, { issues: [issue('warning', 'w'), issue('error', 'node x has no input'), issue('error', 'cycle')] }),
    )
    useRun.setState({ run: { id: 'run-abc123' } as RunRecord, error: null })
    await useRun.getState().apply()
    expect(useRun.getState().error).toBe('node x has no input; cycle')
  })

  it('an error body with a hint reads as words', async () => {
    vi.mocked(api.emit).mockRejectedValue(
      new ApiError(403, { error: 'monitor_mode', mode: 'monitor', hint: 'only the owner can switch the mode, from the canvas' }),
    )
    useRun.setState({ run: { id: 'run-abc123' } as RunRecord, error: null })
    await useRun.getState().emit('answer', 'x')
    expect(useRun.getState().error).toBe('monitor_mode: only the owner can switch the mode, from the canvas')
  })

  it('emit puts a failure in error and reports it', async () => {
    vi.mocked(api.emit).mockRejectedValue(new Error('no open wake'))
    useRun.setState({ run: { id: 'run-abc123' } as RunRecord, error: null })
    await expect(useRun.getState().emit('answer', 'x')).resolves.toBe(false)
    expect(useRun.getState().error).toBe('no open wake')
  })

  it('done puts a failure in error and reports it', async () => {
    vi.mocked(api.done).mockRejectedValue(new Error('run not live'))
    useRun.setState({ run: { id: 'run-abc123' } as RunRecord, error: null })
    await expect(useRun.getState().done()).resolves.toBe(false)
    expect(useRun.getState().error).toBe('run not live')
  })

  describe('budget ping refresh', () => {
    const PING = { id: 7, budget_usd: 20, spent: 20.1 }
    const attachLive = async (ping: typeof PING | null = null) => {
      vi.mocked(api.run).mockResolvedValueOnce({ run: record('running'), events: [], budget_ping: ping })
      await useRun.getState().attach('run-abc123', titleFor)
      return vi.mocked(connectRun).mock.calls[0][2] as (e: RunEvent) => void
    }

    afterEach(() => vi.useRealTimers())

    it('a burst of usage events makes no run request', async () => {
      const onEvent = await attachLive()
      for (let i = 0; i < 20; i++) onEvent(ev('usage', 'draft', 1, { cost: 0.01 }))
      await Promise.resolve()
      expect(api.run).toHaveBeenCalledTimes(1) // the attach
    })

    it('a notified event re-reads the ping', async () => {
      const onEvent = await attachLive()
      vi.mocked(api.run).mockResolvedValueOnce({ run: record('running'), events: [], budget_ping: PING })
      onEvent(ev('notified', null, null, {}))
      await vi.waitFor(() => expect(useRun.getState().budgetPing).toEqual(PING))
      expect(api.run).toHaveBeenCalledTimes(2)
    })

    it('a set ping is refreshed every 30 s and cleared when the run has none', async () => {
      vi.useFakeTimers()
      await attachLive(PING)
      expect(useRun.getState().budgetPing).toEqual(PING)
      vi.mocked(api.run).mockResolvedValue({ run: record('running'), events: [], budget_ping: null })
      await vi.advanceTimersByTimeAsync(29_000)
      expect(api.run).toHaveBeenCalledTimes(1)
      await vi.advanceTimersByTimeAsync(2_000)
      expect(api.run).toHaveBeenCalledTimes(2)
      expect(useRun.getState().budgetPing).toBeNull()
      await vi.advanceTimersByTimeAsync(90_000) // nothing left to refresh
      expect(api.run).toHaveBeenCalledTimes(2)
    })

    it('one request at a time, and an older response is ignored', async () => {
      vi.useFakeTimers()
      const onEvent = await attachLive(PING)
      let first!: (v: Awaited<ReturnType<typeof api.run>>) => void
      vi.mocked(api.run).mockImplementationOnce(() => new Promise((r) => { first = r }))
      onEvent(ev('notified', null, null, {}))
      onEvent(ev('notified', null, null, {})) // while the first is in flight
      expect(api.run).toHaveBeenCalledTimes(2)
      vi.mocked(api.run).mockResolvedValueOnce({ run: record('running'), events: [], budget_ping: null })
      first({ run: record('running'), events: [], budget_ping: PING })
      await vi.advanceTimersByTimeAsync(0)
      expect(api.run).toHaveBeenCalledTimes(3) // the queued re-read ran after the first
      expect(useRun.getState().budgetPing).toBeNull() // the later answer wins
    })
  })
})
