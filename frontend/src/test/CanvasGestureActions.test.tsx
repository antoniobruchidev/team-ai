import { ReactFlowProvider, useReactFlow } from '@xyflow/react'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useEffect, type ReactNode } from 'react'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi, type Mock } from 'vitest'
import type { GestureAction } from '../gestures/recognizer'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: {
      box: vi.fn(), ports: vi.fn(), workflow: vi.fn(), saveWorkflow: vi.fn(async () => ({})), nodes: vi.fn(),
      libraryVersion: vi.fn(), nodeLastRun: vi.fn(), nodeHistory: vi.fn(), workflowWaiting: vi.fn(),
    },
  }
})

// ReactFlow as is, with its props kept: the mouse-drag test feeds onNodesChange as React Flow does.
let flowProps: { onNodesChange?: (changes: unknown[]) => void } | null = null
vi.mock('@xyflow/react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@xyflow/react')>()
  const Real = actual.ReactFlow as unknown as (p: Record<string, unknown>) => ReactNode
  return {
    ...actual,
    ReactFlow: function CapturedReactFlow(p: Record<string, unknown>) {
      flowProps = p // the last one rendered: the root canvas (no box is open in that test)
      return <Real {...p} />
    },
  }
})

// The controller is Task 3's; here it only hands the canvas its actions.
interface GestureProps {
  slug: string
  bounds: { left: number; top: number; width: number; height: number } | null
  canvasKey?: string
  onActions: (a: GestureAction[]) => void
}
const mounted = new Set<symbol>()
let props: GestureProps | null = null
vi.mock('../components/CanvasGestures', () => ({
  default: function MockGestures(p: GestureProps) {
    props = p
    useEffect(() => {
      const me = Symbol('gestures')
      mounted.add(me)
      return () => {
        mounted.delete(me)
      }
    }, [])
    return null
  },
}))

import { api, type BoxData } from '../api/client'
import Canvas from '../components/Canvas'
import { DOUBLE_PINCH_MS } from '../gestures/canvasActions'
import { initialRunData, useRun } from '../store/run'
import { useWindows } from '../store/windows'
import { useWorkflow } from '../store/workflow'
import type { NodeTypeInfo, WfNode, Workflow } from '../types'

const LEFT = 100
const TOP = 50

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

const info = (name: string, family = 'x'): NodeTypeInfo => ({
  name, family, title: name, description: '', inputs: [], outputs: [], config_schema: {}, ui: {},
})
const REGISTRY = [info('text'), info('group', 'box'), info('display')]
const node = (id: string, type: string, x = 0, y = 0, config: Record<string, unknown> = {}): WfNode =>
  ({ id, type, title: id, position: { x, y }, config })

const workflow = (): Workflow => ({
  version: 1, name: 'Flow', slug: 'flow', revision: 1,
  nodes: [node('a', 'text'), node('b', 'text', 160), node('box', 'group', 320), node('disp', 'display', 480)],
  edges: [],
  settings: { concurrency: 4, max_iterations_per_node: 20 },
})
const BOX: BoxData = {
  node: 'box', type: 'group', title: 'box', published: false, registry_name: null, optional: [],
  graph: { nodes: [node('in1', 'text', 0, 0), node('in2', 'text', 200, 0)], edges: [], inputs: [], outputs: [] },
}

let flow: ReturnType<typeof useReactFlow> | null = null
function Probe() {
  const f = useReactFlow()
  useEffect(() => {
    flow = f
  })
  return null
}

let hit: Element | null = null
let moveNode: Mock<(id: string, position: { x: number; y: number }) => void>
let openDisplay: Mock<(id: string) => void>
let frames: (() => void)[] = []
let clock = 1000

beforeEach(() => {
  vi.clearAllMocks()
  mounted.clear()
  props = null
  hit = null
  frames = []
  clock = 1000
  vi.spyOn(performance, 'now').mockImplementation(() => clock)
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => frames.push(() => cb(0)))
  vi.stubGlobal('cancelAnimationFrame', () => {})
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    return this.classList.contains('react-flow') ? new DOMRect(LEFT, TOP, 800, 600) : new DOMRect(0, 0, 0, 0)
  })
  document.elementFromPoint = vi.fn(() => hit)
  vi.mocked(api.box).mockResolvedValue(BOX)
  vi.mocked(api.ports).mockResolvedValue({ inputs: [], outputs: [] })
  useWorkflow.setState({ ...useWorkflow.getInitialState(), registry: REGISTRY, workflow: workflow(), revision: 1 })
  const realMove = useWorkflow.getState().moveNode
  moveNode = vi.fn(realMove)
  useWorkflow.setState({ moveNode })
  openDisplay = vi.fn()
  useWindows.setState({ openDisplay })
  useRun.setState({ ...initialRunData() })
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

const canvas = async () => {
  render(
    <ReactFlowProvider>
      <Canvas />
      <Probe />
    </ReactFlowProvider>,
  )
  await waitFor(() => expect(props?.bounds).not.toBeNull())
}
const flowNode = (id: string) => document.querySelector(`.react-flow__node[data-id="${id}"]`) as HTMLElement
const send = (...a: GestureAction[]) => act(() => props!.onActions(a))
const runFrames = () =>
  act(() => {
    const now = frames
    frames = []
    for (const f of now) f()
  })
const pos = (id: string) => useWorkflow.getState().workflow!.nodes.find((n) => n.id === id)!.position
const shown = (id: string) => flowNode(id).style.transform
const H = 'h1'

/** A brief pinch and release over `id`. */
const tap = (id: string | null, x = 10, y = 10) => {
  hit = id ? flowNode(id) : null
  send({ type: 'pinchStart', hand: H, x, y })
  send({ type: 'tap', hand: H, x, y }, { type: 'pinchRelease', hand: H, x, y })
}
const beginDrag = (id: string, ox = 10, oy = 10) => {
  hit = flowNode(id)
  send({ type: 'pinchStart', hand: H, x: ox, y: oy })
  send({ type: 'dragStart', hand: H, x: ox + 13, y: oy, originX: ox, originY: oy })
}
const move = (dx: number, dy: number) => send({ type: 'dragMove', hand: H, x: 10 + dx, y: 10 + dy, dx, dy })
const drop = (dx: number, dy: number) =>
  send({ type: 'drop', hand: H, x: 10 + dx, y: 10 + dy, dx, dy }, { type: 'pinchRelease', hand: H, x: 10 + dx, y: 10 + dy })

describe('the gesture controller on the canvas', () => {
  it('mounts exactly one, for the workflow on screen, with the React Flow bounds', async () => {
    await canvas()
    expect(mounted.size).toBe(1)
    expect(props!.slug).toBe('flow')
    expect(props!.bounds).toEqual({ left: LEFT, top: TOP, width: 800, height: 600 })
    expect(props!.canvasKey).toBe('')
  })
})

describe('select and open', () => {
  it('a pinch selects the one node at its start position, as a click does', async () => {
    await canvas()
    act(() => useWorkflow.getState().select('b'))
    tap('a', 30, 40)
    expect(document.elementFromPoint).toHaveBeenCalledWith(LEFT + 30, TOP + 40)
    expect(useWorkflow.getState().selectedId).toBe('a')
    expect(flowNode('a').classList.contains('selected')).toBe(true)
    expect(flowNode('b').classList.contains('selected')).toBe(false)
  })

  it('a pinch over the controls, an overlay or empty canvas selects nothing', async () => {
    await canvas()
    hit = document.querySelector('.react-flow__controls button')
    send({ type: 'pinchStart', hand: H, x: 5, y: 5 }, { type: 'tap', hand: H, x: 5, y: 5 })
    expect(useWorkflow.getState().selectedId).toBeNull()
    hit = document.body
    send({ type: 'pinchStart', hand: H, x: 5, y: 5 }, { type: 'tap', hand: H, x: 5, y: 5 })
    tap(null)
    expect(useWorkflow.getState().selectedId).toBeNull()
  })

  it('two taps on a box within the window open it once through the double-click path', async () => {
    await canvas()
    const openBox = vi.spyOn(useWorkflow.getState(), 'openBox')
    tap('box')
    clock += DOUBLE_PINCH_MS - 50
    tap('box')
    await screen.findByText('in1')
    expect(api.box).toHaveBeenCalledTimes(1)
    expect(api.box).toHaveBeenCalledWith('flow', 'box')
    expect(openBox).toHaveBeenCalledTimes(1)
  })

  it('two taps too far apart, or on different nodes, only select', async () => {
    await canvas()
    tap('box')
    clock += DOUBLE_PINCH_MS + 1
    tap('box')
    tap('disp')
    expect(api.box).not.toHaveBeenCalled()
    expect(openDisplay).not.toHaveBeenCalled()
    expect(useWorkflow.getState().selectedId).toBe('disp')
  })

  it('a double pinch on a Display opens its window once', async () => {
    await canvas()
    tap('disp')
    clock += 100
    tap('disp')
    clock += 100
    tap('disp') // a third tap starts a new pair
    expect(openDisplay).toHaveBeenCalledTimes(1)
    expect(openDisplay).toHaveBeenCalledWith('disp')
  })
})

describe('drag', () => {
  it('converts pointer travel at non-unit zoom and writes one snapped position on drop', async () => {
    await canvas()
    await act(async () => {
      await flow!.setViewport({ x: 0, y: 0, zoom: 2 })
    })
    beginDrag('a')
    move(41, 17) // flow (20.5, 8.5) snaps to (24, 8)
    expect(shown('a')).toBe('translate(24px,8px)')
    expect(moveNode).not.toHaveBeenCalled()
    expect(pos('a')).toEqual({ x: 0, y: 0 })
    drop(100, 50) // flow (50, 25) snaps to (48, 24)
    expect(moveNode).toHaveBeenCalledTimes(1)
    expect(moveNode).toHaveBeenCalledWith('a', { x: 48, y: 24 })
    expect(pos('a')).toEqual({ x: 48, y: 24 })
    expect(shown('a')).toBe('translate(48px,24px)')
    expect(useWorkflow.getState().selectedId).toBe('a')
  })

  it.each(['trackingLost', 'zoom', 'reset'] as const)('a cancel (%s) mid-drag reverts the preview and writes nothing', async (reason) => {
    await canvas()
    beginDrag('a')
    move(40, 40)
    expect(shown('a')).toBe('translate(40px,40px)')
    send({ type: 'cancel', hand: H, reason, dragging: true }, { type: 'cursorLost', hand: H })
    expect(shown('a')).toBe('translate(0px,0px)')
    drop(80, 80) // a stray drop for the cancelled pinch
    expect(moveNode).not.toHaveBeenCalled()
    expect(pos('a')).toEqual({ x: 0, y: 0 })
  })

  it('a node removed mid-drag gets no write', async () => {
    await canvas()
    beginDrag('a')
    move(40, 40)
    act(() => useWorkflow.getState().removeNode('a'))
    drop(80, 80)
    expect(moveNode).not.toHaveBeenCalled()
  })

  it('a box opened mid-drag (editing locked) ends the drag with no write', async () => {
    await canvas()
    beginDrag('a')
    move(40, 40)
    await act(() => useWorkflow.getState().openBox('box'))
    await screen.findByText('in1')
    drop(80, 80)
    act(() => useWorkflow.getState().closeBox(0))
    await screen.findByText('a')
    expect(moveNode).not.toHaveBeenCalled()
    expect(pos('a')).toEqual({ x: 0, y: 0 })
    expect(shown('a')).toBe('translate(0px,0px)')
  })

  it('a real pointer pressed mid-drag takes over: the preview reverts and the drop writes nothing', async () => {
    await canvas()
    beginDrag('a')
    move(40, 40)
    fireEvent.pointerDown(document.querySelector('.react-flow__pane')!)
    expect(shown('a')).toBe('translate(0px,0px)')
    move(48, 48)
    expect(shown('a')).toBe('translate(0px,0px)')
    drop(80, 80)
    fireEvent.pointerUp(window)
    expect(moveNode).not.toHaveBeenCalled()
  })

  it('a pinch that starts while a real pointer is held is ignored', async () => {
    await canvas()
    fireEvent.pointerDown(flowNode('b'))
    beginDrag('a')
    move(40, 40)
    expect(shown('a')).toBe('translate(0px,0px)')
    drop(80, 80)
    expect(moveNode).not.toHaveBeenCalled()
    fireEvent.pointerUp(window)
    beginDrag('a')
    drop(16, 16)
    expect(moveNode).toHaveBeenCalledTimes(1)
  })
})

describe('zoom', () => {
  it('keeps the flow point under the midpoint, one viewport write per frame, nodes unmoved', async () => {
    await canvas()
    await act(async () => {
      await flow!.setViewport({ x: 0, y: 0, zoom: 1 })
    })
    const setViewport = vi.spyOn(flow!, 'setViewport')
    send({ type: 'zoomStart', x: 200, y: 100, separation: 100 })
    send({ type: 'zoomUpdate', x: 210, y: 105, separation: 120, scale: 1.2 })
    send({ type: 'zoomUpdate', x: 220, y: 110, separation: 150, scale: 1.5 })
    expect(frames).toHaveLength(1)
    runFrames()
    const v = flow!.getViewport()
    expect(v.zoom).toBeCloseTo(1.5)
    expect(v.x).toBeCloseTo(220 - 200 * 1.5)
    expect(v.y).toBeCloseTo(110 - 100 * 1.5)
    const under = flow!.screenToFlowPosition({ x: LEFT + 220, y: TOP + 110 }, { snapToGrid: false })
    expect(under.x).toBeCloseTo(200)
    expect(under.y).toBeCloseTo(100)
    send({ type: 'zoomEnd', x: 220, y: 110, separation: 150, scale: 1.5 })
    expect(moveNode).not.toHaveBeenCalled()
    expect(pos('a')).toEqual({ x: 0, y: 0 })
    expect(pos('b')).toEqual({ x: 160, y: 0 })
    for (const call of setViewport.mock.calls) expect(call[1]?.duration ?? 0).toBe(0)
  })

  it('clamps to the canvas zoom limits', async () => {
    await canvas()
    await act(async () => {
      await flow!.setViewport({ x: 0, y: 0, zoom: 1 })
    })
    send({ type: 'zoomStart', x: 200, y: 100, separation: 100 })
    send({ type: 'zoomUpdate', x: 200, y: 100, separation: 1000, scale: 10 })
    runFrames()
    expect(flow!.getViewport().zoom).toBe(2)
    send({ type: 'zoomUpdate', x: 200, y: 100, separation: 10, scale: 0.1 })
    runFrames()
    expect(flow!.getViewport().zoom).toBe(0.5)
    send({ type: 'zoomEnd', x: 200, y: 100, separation: 10, scale: 0.1 })
  })
})

describe('inside an open box', () => {
  beforeEach(async () => {
    await act(() => useWorkflow.getState().openBox('box'))
  })

  it('keeps one controller, keyed to the box; selects and zooms but never moves a node', async () => {
    await canvas()
    await screen.findByText('in1')
    expect(mounted.size).toBe(1)
    expect(props!.canvasKey).toBe('box')
    await waitFor(() => expect(props!.bounds).not.toBeNull())
    tap('box.in1')
    expect(useWorkflow.getState().selectedId).toBe('box.in1')
    const before = shown('box.in1')
    beginDrag('box.in2')
    move(40, 40)
    expect(shown('box.in2')).toBe('translate(200px,0px)')
    drop(80, 80)
    expect(moveNode).not.toHaveBeenCalled()
    expect(shown('box.in1')).toBe(before)
    const view = () => (document.querySelector('.box-view .react-flow__viewport') as HTMLElement).style.transform
    const was = view()
    send({ type: 'zoomStart', x: 200, y: 100, separation: 100 })
    send({ type: 'zoomUpdate', x: 200, y: 100, separation: 150, scale: 1.5 })
    runFrames()
    send({ type: 'zoomEnd', x: 200, y: 100, separation: 150, scale: 1.5 })
    expect(view()).not.toBe(was)
  })
})

describe('the mouse keeps its paths', () => {
  it('click selects, double click opens a box', async () => {
    await canvas()
    fireEvent.click(flowNode('a'))
    expect(useWorkflow.getState().selectedId).toBe('a')
    fireEvent.doubleClick(flowNode('box'))
    await screen.findByText('in1')
    expect(api.box).toHaveBeenCalledTimes(1)
  })
})

describe('final fix wave: real input wins', () => {
  it('a wheel on the canvas interrupts a gesture drag without blocking the next one', async () => {
    await canvas()
    beginDrag('a')
    move(40, 40)
    expect(shown('a')).toBe('translate(40px,40px)')
    fireEvent.wheel(document.querySelector('.react-flow__pane')!)
    expect(shown('a')).toBe('translate(0px,0px)')
    move(48, 48)
    drop(80, 80)
    expect(moveNode).not.toHaveBeenCalled()
    beginDrag('a') // no pointer is held: a new pinch works at once
    drop(16, 16)
    expect(moveNode).toHaveBeenCalledTimes(1)
  })

  it('a wheel on the canvas ends a gesture zoom', async () => {
    await canvas()
    await act(async () => {
      await flow!.setViewport({ x: 0, y: 0, zoom: 1 })
    })
    send({ type: 'zoomStart', x: 200, y: 100, separation: 100 })
    send({ type: 'zoomUpdate', x: 200, y: 100, separation: 150, scale: 1.5 })
    fireEvent.wheel(document.querySelector('.react-flow__pane')!)
    runFrames()
    expect(flow!.getViewport().zoom).toBe(1)
    send({ type: 'zoomUpdate', x: 200, y: 100, separation: 180, scale: 1.8 })
    expect(frames).toHaveLength(0)
    send({ type: 'zoomEnd', x: 200, y: 100, separation: 180, scale: 1.8 })
    expect(flow!.getViewport().zoom).toBe(1)
  })

  it('a pointerup that something stops from bubbling still releases the real pointer', async () => {
    await canvas()
    fireEvent.pointerDown(flowNode('b'))
    flowNode('b').addEventListener('pointerup', (e) => e.stopPropagation())
    fireEvent.pointerUp(flowNode('b'))
    beginDrag('a')
    drop(16, 16)
    expect(moveNode).toHaveBeenCalledTimes(1)
  })

  it('a context menu releases the real pointer', async () => {
    await canvas()
    fireEvent.pointerDown(flowNode('b'))
    fireEvent.contextMenu(flowNode('b'))
    beginDrag('a')
    drop(16, 16)
    expect(moveNode).toHaveBeenCalledTimes(1)
  })

  it('a tap on a control inside a node selects that node, but a pinch there never drags it', async () => {
    await canvas()
    const control = document.createElement('button')
    flowNode('a').appendChild(control)
    hit = control
    send({ type: 'pinchStart', hand: H, x: 10, y: 10 })
    send({ type: 'tap', hand: H, x: 10, y: 10 }, { type: 'pinchRelease', hand: H, x: 10, y: 10 })
    expect(useWorkflow.getState().selectedId).toBe('a')
    act(() => useWorkflow.getState().select(null))
    hit = control
    send({ type: 'pinchStart', hand: H, x: 10, y: 10 })
    send({ type: 'dragStart', hand: H, x: 23, y: 10, originX: 10, originY: 10 })
    move(40, 40)
    expect(shown('a')).toBe('translate(0px,0px)')
    drop(80, 80)
    expect(moveNode).not.toHaveBeenCalled()
  })

  it('a pinch on a .nodrag area inside a node selects it but never drags it', async () => {
    await canvas()
    const area = document.createElement('div')
    area.className = 'nodrag'
    flowNode('a').appendChild(area)
    hit = area
    send({ type: 'pinchStart', hand: H, x: 10, y: 10 })
    send({ type: 'dragStart', hand: H, x: 23, y: 10, originX: 10, originY: 10 })
    move(40, 40)
    drop(80, 80)
    expect(moveNode).not.toHaveBeenCalled()
    tap(null)
    hit = area
    send({ type: 'pinchStart', hand: H, x: 10, y: 10 })
    send({ type: 'tap', hand: H, x: 10, y: 10 }, { type: 'pinchRelease', hand: H, x: 10, y: 10 })
    expect(useWorkflow.getState().selectedId).toBe('a')
  })
})

describe('the mouse drag path, with the gesture applier mounted', () => {
  it('previews while React Flow reports dragging, then writes exactly one moveNode on release', async () => {
    await canvas()
    expect(props).not.toBeNull() // the gesture controller and its applier are mounted
    const change = (x: number, y: number, dragging: boolean) =>
      act(() => flowProps!.onNodesChange!([{ type: 'position', id: 'a', position: { x, y }, dragging }]))
    change(16, 8, true)
    change(40, 24, true)
    expect(shown('a')).toBe('translate(40px,24px)')
    expect(moveNode).not.toHaveBeenCalled()
    expect(pos('a')).toEqual({ x: 0, y: 0 })
    change(48, 24, false)
    expect(moveNode).toHaveBeenCalledTimes(1)
    expect(moveNode).toHaveBeenCalledWith('a', { x: 48, y: 24 })
    expect(pos('a')).toEqual({ x: 48, y: 24 })
    expect(shown('a')).toBe('translate(48px,24px)')
  })
})
