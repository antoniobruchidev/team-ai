import { act, cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeAll, beforeEach, expect, test, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { ...actual.api, nodeLastRun: vi.fn(async () => null) } }
})

import { initialRunData, useRun } from '../store/run'
import { useWindows } from '../store/windows'
import { useWorkflow } from '../store/workflow'
import type { RunRecord, WfNode, Workflow } from '../types'
import type { TvMessage } from './protocol'
import type { TvSource } from './sources'
import TvApp, { DIM_MS } from './TvApp'

beforeAll(() => {
  class RO {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  globalThis.ResizeObserver ??= RO as unknown as typeof ResizeObserver
  globalThis.DOMMatrixReadOnly ??= class {
    m22 = 1
    constructor() {}
  } as unknown as typeof DOMMatrixReadOnly
})

const node = (id: string, type: string): WfNode => ({ id, type, title: id, position: { x: 0, y: 0 }, config: {} })
const wf = (): Workflow =>
  ({ version: 1, name: 'a', slug: 'a', revision: 1, nodes: [node('d1', 'display'), node('t1', 'text')], edges: [], settings: {} }) as unknown as Workflow
const run = (id: string) => ({ id, workflow_slug: 'a', status: 'running', workflow_snapshot: null }) as unknown as RunRecord

let feed: (m: TvMessage) => void = () => {}
let close: () => void = () => {}
const source: TvSource = {
  start: (onMessage, onClosed) => {
    feed = (m) => act(() => onMessage(m))
    close = () => act(() => onClosed())
  },
  stop: vi.fn(),
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  useWorkflow.setState({ ...useWorkflow.getInitialState() })
  useRun.setState({ ...initialRunData() })
  useWindows.setState({ displays: [] })
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

const live = () => {
  feed({ type: 'hello', v: 1, slug: 'a' })
  feed({ type: 'snapshot', v: 1, workflow: wf(), registry: [], ports: {}, run: run('r1'), events: [] })
}

test('dims after DIM_MS without a message, and on close; any message brings it back', () => {
  render(<TvApp source={source} media={new Map()} />)
  live()
  expect(document.body.classList.contains('tv-dimmed')).toBe(false)
  act(() => vi.advanceTimersByTime(DIM_MS))
  expect(document.body.classList.contains('tv-dimmed')).toBe(true)
  feed({ type: 'keepalive', v: 1 })
  expect(document.body.classList.contains('tv-dimmed')).toBe(false)
  close()
  expect(document.body.classList.contains('tv-dimmed')).toBe(true)
})

test('a too-old feed shows the update frame and draws nothing of it', () => {
  render(<TvApp source={source} media={new Map()} />)
  feed({ type: 'hello', v: 9, slug: 'a' })
  feed({ type: 'snapshot', v: 9, workflow: wf(), registry: [], ports: {}, run: null, events: [] })
  expect(screen.getByText('Update TeamAI to cast')).toBeInTheDocument()
  expect(useWorkflow.getState().workflow).toBeNull()
})

test('gone shows its frame', () => {
  render(<TvApp source={source} media={new Map()} />)
  live()
  feed({ type: 'gone', v: 1 })
  expect(screen.getByText('This workflow is no longer available')).toBeInTheDocument()
})

test("a Display's finished run opens its window; a new run closes every window", () => {
  render(<TvApp source={source} media={new Map()} />)
  live()
  const ev = (type: string, node_id: string, seq: number) =>
    ({ type: 'run_event', v: 1, run_id: 'r1', event: { seq, run_id: 'r1', ts: seq, type, node_id, iteration: 1, payload: {} } }) as TvMessage
  feed(ev('node_finished', 't1', 1))
  expect(useWindows.getState().displays).toEqual([])
  feed(ev('node_finished', 'd1', 2))
  expect(useWindows.getState().displays).toEqual(['d1'])
  feed({ type: 'run_attached', v: 1, run: run('r2'), events: [] })
  expect(useWindows.getState().displays).toEqual([])
})

test('nothing is ever selected and no box is open', () => {
  render(<TvApp source={source} media={new Map()} />)
  live()
  useWorkflow.setState({ selectedId: 't1', openPath: ['t1'] })
  feed({ type: 'workflow_changed', v: 1, workflow: wf() })
  expect(useWorkflow.getState().selectedId).toBeNull()
  expect(useWorkflow.getState().openPath).toEqual([])
})
