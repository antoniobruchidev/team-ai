import { beforeEach, expect, test } from 'vitest'
import { initialRunData, useRun } from '../store/run'
import { useWorkflow } from '../store/workflow'
import type { RunEvent, RunRecord, WfNode, Workflow } from '../types'
import { applyTvMessage, inlineMediaResolver, NO_MEDIA } from './applyFeed'
import { useTvCameraStore } from './camera'
import type { TvMessage } from './protocol'

const node = (id: string, x = 0): WfNode =>
  ({ id, type: 'display', title: id, position: { x, y: 0 }, config: {} }) as unknown as WfNode
const wf = (slug: string, ids: string[], revision = 1): Workflow =>
  ({ version: 1, name: slug, slug, nodes: ids.map((i) => node(i)), edges: [], settings: {}, revision }) as unknown as Workflow
const rec = (id: string, status = 'running'): RunRecord =>
  ({ id, workflow_slug: 'a', status, workflow_snapshot: null }) as unknown as RunRecord
const ev = (run_id: string, seq: number, type: string, node_id: string | null, payload = {}): RunEvent =>
  ({ seq, run_id, ts: seq, type, node_id, iteration: 0, payload }) as unknown as RunEvent
const snap = (workflow: Workflow, run: RunRecord | null = null, events: RunEvent[] = []): TvMessage => ({
  type: 'snapshot', v: 1, workflow, registry: [], ports: { [workflow.nodes[0]?.id ?? 'x']: { inputs: [], outputs: [] } }, run, events,
})

beforeEach(() => {
  useWorkflow.setState({ workflow: null, portsByNode: {}, registry: [] })
  useRun.setState({ ...initialRunData() })
  useTvCameraStore.getState().reset()
})

test('snapshot then workflow_changed reports the added node', () => {
  const media = new Map<string, string>()
  expect(applyTvMessage(snap(wf('a', ['n1'])), media).status).toBe('live')
  const r = applyTvMessage({ type: 'workflow_changed', v: 1, workflow: wf('a', ['n1', 'n2'], 2) }, media)
  expect(r.changed).toEqual(['n2'])
  expect(useWorkflow.getState().workflow?.nodes.map((n) => n.id)).toEqual(['n1', 'n2'])
})

test('workflow_changed reports a node whose JSON changed', () => {
  const media = new Map<string, string>()
  applyTvMessage(snap(wf('a', ['n1', 'n2'])), media)
  const next = wf('a', ['n1', 'n2'], 2)
  next.nodes[1] = node('n2', 50)
  expect(applyTvMessage({ type: 'workflow_changed', v: 1, workflow: next }, media).changed).toEqual(['n2'])
})

test('a run_event for another run changes nothing; one for the current run applies', () => {
  const media = new Map<string, string>()
  applyTvMessage(snap(wf('a', ['n1']), rec('r1')), media)
  applyTvMessage({ type: 'run_event', v: 1, run_id: 'r2', event: ev('r2', 1, 'node_started', 'n1') }, media)
  expect(useRun.getState().nodes).toEqual({})
  applyTvMessage({ type: 'run_event', v: 1, run_id: 'r1', event: ev('r1', 1, 'node_started', 'n1') }, media)
  expect(useRun.getState().nodes.n1?.status).toBe('running')
})

test('run_attached resets run data', () => {
  const media = new Map<string, string>()
  applyTvMessage(snap(wf('a', ['n1']), rec('r1'), [ev('r1', 1, 'node_started', 'n1')]), media)
  applyTvMessage({ type: 'run_attached', v: 1, run: rec('r2'), events: [] }, media)
  expect(useRun.getState().run?.id).toBe('r2')
  expect(useRun.getState().nodes).toEqual({})
})

test('a snapshot of another workflow leaves nothing of the first', () => {
  const media = new Map<string, string>()
  applyTvMessage(snap(wf('a', ['n1']), rec('r1'), [ev('r1', 1, 'node_started', 'n1')]), media)
  useWorkflow.setState({ selectedId: 'n1' })
  applyTvMessage(snap(wf('b', ['m1'])), media)
  const w = useWorkflow.getState()
  expect(w.workflow?.slug).toBe('b')
  expect(Object.keys(w.portsByNode)).toEqual(['m1'])
  expect(w.selectedId).toBeNull()
  const r = useRun.getState()
  expect(r.run).toBeNull()
  expect(r.nodes).toEqual({})
  expect(r.timeline).toEqual([])
})

test('hello with an unknown version is too_old; gone is gone; keepalive is a no-op', () => {
  const media = new Map<string, string>()
  expect(applyTvMessage({ type: 'hello', v: 9, slug: 'a' }, media)).toEqual({ status: 'too_old' })
  expect(applyTvMessage({ type: 'hello', v: 1, slug: 'a' }, media)).toEqual({})
  expect(applyTvMessage({ type: 'gone', v: 1 }, media)).toEqual({ status: 'gone' })
  expect(applyTvMessage({ type: 'keepalive', v: 1 }, media)).toEqual({})
})

test('media is stored as a data URL and the inline resolver finds it', () => {
  const media = new Map<string, string>()
  applyTvMessage({ type: 'media', v: 1, key: 'storage:n1:a/b.png', mime: 'image/jpeg', data: 'QQ==' }, media)
  applyTvMessage({ type: 'media', v: 1, key: 'file:f1', mime: 'text/plain', data: 'Qg==' }, media)
  const r = inlineMediaResolver(media)
  expect(r('thumb', 'a', 'n1', 'a/b.png')).toBe('data:image/jpeg;base64,QQ==')
  expect(r('file', 'a', 'n1', 'a/b.png')).toBe('data:image/jpeg;base64,QQ==')
  expect(r('handed', 'a', 'f1')).toBe('data:text/plain;base64,Qg==')
  expect(r('thumb', 'a', 'n1', 'missing.png')).toBe(NO_MEDIA)
  expect(r('handed', 'a', 'gone')).toBe(NO_MEDIA)
})

test('ignores a message type it does not know', () => {
  const media = new Map<string, string>()
  applyTvMessage(snap(wf('a', ['n1'])), media)
  const before = { wf: useWorkflow.getState(), run: useRun.getState(), cam: useTvCameraStore.getState() }
  expect(applyTvMessage({ type: 'mystery', v: 1 } as unknown as TvMessage, media)).toEqual({})
  expect(useWorkflow.getState()).toBe(before.wf)
  expect(useRun.getState()).toBe(before.run)
  expect(useTvCameraStore.getState()).toBe(before.cam)
  expect(media.size).toBe(0)
})

test('a camera message sets the camera, and hello resets it', () => {
  const media = new Map<string, string>()
  const box = {
    node: 'b1', type: 'group', title: 'Box', published: false, registry_name: null, optional: [],
    graph: { nodes: [node('render')], edges: [], inputs: [], outputs: [] },
  }
  const ports = { 'b1.render': { inputs: [], outputs: [] } }
  expect(applyTvMessage({ type: 'camera', v: 1, path: ['b1'], focus: 'b1.render', boxes: [box], ports }, media)).toEqual({})
  const c = useTvCameraStore.getState()
  expect(c.path).toEqual(['b1'])
  expect(c.focus).toBe('b1.render')
  expect(c.boxes).toEqual([box])
  expect(c.ports).toEqual(ports)
  applyTvMessage({ type: 'hello', v: 1, slug: 'a' }, media)
  const r = useTvCameraStore.getState()
  expect(r.path).toEqual([])
  expect(r.focus).toBeNull()
  expect(r.boxes).toEqual([])
  expect(r.ports).toEqual({})
})
