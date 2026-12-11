import { act, cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, beforeEach, expect, test, vi } from 'vitest'
import { api, setTvData } from '../api/client'
import { initialRunData, useRun } from '../store/run'
import { useWindows } from '../store/windows'
import { useWorkflow } from '../store/workflow'
import type { RunRecord, WfNode, Workflow } from '../types'
import type { TvMessage } from './protocol'
import { castSource, type CastReceiverContext, type TvSource } from './sources'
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
  setTvData({ nodeLastRun: async () => null, blob: async () => ({ value: null }) })
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  setTvData(null)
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

test('an open text wait takes no typing and no Enter; nothing is sent', async () => {
  vi.useRealTimers()
  const provide = vi.spyOn(api, 'provideInput').mockResolvedValue(undefined as never)
  render(<TvApp source={source} media={new Map()} />)
  live()
  act(() => useRun.setState({ pendingInputs: [{ nodeId: 't1', iteration: 1, prompt: 'Say something', schema: { type: 'string' } }] }))
  const box = screen.getByLabelText('Your input') as HTMLTextAreaElement
  expect(document.activeElement).not.toBe(box)
  const user = userEvent.setup({ delay: null })
  await user.type(box, 'hello{Enter}')
  await user.tab()
  await user.keyboard('{Enter}')
  await user.keyboard(' ')
  expect(box.value).toBe('')
  expect(provide).not.toHaveBeenCalled()
  expect(screen.getByRole('dialog', { name: 'Human input' }).closest('[inert]')).not.toBeNull()
  expect(document.getElementById('fw-layer')?.inert).toBe(true)
})

test("relayed: a Display's finished run opens its window with its markdown, and nothing is fetched", async () => {
  vi.useRealTimers()
  const fetch = vi.fn()
  vi.stubGlobal('fetch', fetch)
  let phone: (data: string) => void = () => {}
  const ctx: CastReceiverContext = {
    addCustomMessageListener: (_ns, cb) => {
      phone = (data) => act(() => cb({ senderId: 'p', data }))
    },
    sendCustomMessage: () => {},
  }
  const src = castSource(ctx)
  render(<TvApp source={src} media={new Map()} />)
  const send = (m: object) => phone(JSON.stringify(m))
  const ev = (type: string, seq: number, payload = {}) =>
    ({ type: 'run_event', v: 1, run_id: 'r1', event: { seq, run_id: 'r1', ts: seq, type, node_id: 'd1', iteration: 1, payload } })
  send({ type: 'hello', v: 1, slug: 'a' })
  send({ type: 'snapshot', v: 1, workflow: wf(), registry: [], ports: {}, run: run('r1'), events: [] })
  send(ev('node_started', 1, { inputs: { markdown: '# Hello TV' } }))
  send(ev('node_finished', 2, { outputs: {} }))
  expect(useWindows.getState().displays).toEqual(['d1'])
  expect(await screen.findByRole('heading', { name: 'Hello TV' })).toBeInTheDocument()
  expect(fetch).not.toHaveBeenCalled()
})
