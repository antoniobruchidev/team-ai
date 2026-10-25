import { describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: {} }
})

import { applyEvent, initialRunData, type RunData } from '../store/run'
import type { EventType, RunEvent } from '../types'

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

  it('node_waiting_input sets pendingInput', () => {
    const schema = { type: 'string' }
    const waiting = play(ev('node_started', 'ask', 1), ev('node_waiting_input', 'ask', 1, { prompt: 'Approve?', schema }))
    expect(waiting.nodes.ask.status).toBe('waiting')
    expect(waiting.pendingInput).toEqual({ nodeId: 'ask', prompt: 'Approve?', schema })
    const resumed = applyEvent(waiting, ev('node_input_received', 'ask', 1, { value: 'ok' }), titleFor)
    expect(resumed.pendingInput).toBeNull()
    expect(resumed.nodes.ask.status).toBe('running')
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

  it('run_finished sets status', () => {
    const s = play(ev('run_started', null, null), ev('run_finished', null, null, { status: 'completed' }))
    expect(s.status).toBe('completed')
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
    expect(stopped.pendingInput).toBeNull()
    const failed = play(ev('node_started', 'draft', 1), ev('run_finished', null, null, { status: 'failed', error: 'x' }))
    expect(failed.nodes.draft.status).toBe('failed')
  })
})
