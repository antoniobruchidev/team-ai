import { ReactFlowProvider, useReactFlow } from '@xyflow/react'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useEffect, type ReactNode } from 'react'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi, type Mock } from 'vitest'
import type { GestureAction } from '../gestures/recognizer'
import { createGestureApplier, type GestureApplierDeps, type GestureCanvas, type GestureMarks } from '../gestures/canvasActions'
import type { MoveAction, MoveOutcome } from '../moves/controller'
import type { MoveMatch } from '../moves/matcher'

// The real CanvasGestures, with its props kept: the canvas tests feed `onMoves` as it would.
interface GestureProps {
  slug: string
  bounds: { left: number; top: number; width: number; height: number } | null
  onActions: (a: GestureAction[]) => void
  onMoves?: (a: MoveAction[]) => unknown
  camera?: Partial<CameraDeps>
}
let props: GestureProps | null = null
/** The camera the Canvas's own CanvasGestures uses (the Canvas passes none). */
let canvasCamera: Partial<CameraDeps> | undefined
vi.mock('../components/CanvasGestures', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../components/CanvasGestures')>()
  const Real = actual.default as unknown as (p: GestureProps) => ReactNode
  return {
    ...actual,
    default: function CapturedGestures(p: GestureProps) {
      props = p
      return <Real {...p} camera={p.camera ?? canvasCamera} />
    },
  }
})

// The matcher is Task 2's and needs recordings: here it says what the test tells it, and keeps what it was trained on.
let scripted: MoveMatch | null = null
let trainedOn: { moves: { id: string; examples: unknown[][] }[]; idle: unknown } | null = null
vi.mock('../moves/matcher', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../moves/matcher')>()
  return {
    ...actual,
    createMoveMatcher: (moves: { id: string; examples: unknown[][] }[], idle: unknown) => {
      trainedOn = { moves, idle }
      return {
        update: () => {
          const m = scripted
          scripted = null
          return m
        },
        stillHeld: () => false,
        report: () => [],
        reset: () => undefined,
      }
    },
  }
})

// Every applier also reports its marks to the test (the canvas's own onMarks still runs).
let marks: GestureMarks[] = []
vi.mock('../gestures/canvasActions', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../gestures/canvasActions')>()
  return {
    ...actual,
    createGestureApplier: (deps: GestureApplierDeps = {}) =>
      actual.createGestureApplier({ ...deps, onMarks: (m) => (marks.push(m), deps.onMarks?.(m)) }),
  }
})

import { api, gesturesApi, movesApi, type GestureCommand, type MoveList } from '../api/client'
import Canvas from '../components/Canvas'
import CanvasGestures from '../components/CanvasGestures'
import { isLiveWorkflow, pickerOrder, stepWorkflow } from '../components/workflowActions'
import { initialRunData, useRun } from '../store/run'
import { useWindows } from '../store/windows'
import { useWorkflow } from '../store/workflow'
import type { CameraDeps, CameraTracker, TrackerHand } from '../gestures/useCameraGestures'
import { TrackingLost, type RawBody } from '../moves/bodyTracker'
import type { NodeTypeInfo, WfNode, Workflow, WorkflowListItem } from '../types'

const LEFT = 100
const TOP = 50
const W = 800
const H = 600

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

const info = (name: string): NodeTypeInfo => ({
  name, family: 'x', title: name, description: '', inputs: [], outputs: [], config_schema: {}, ui: {},
})
const node = (id: string, x = 0, y = 0): WfNode => ({ id, type: 'text', title: id, position: { x, y }, config: {} })
const workflow = (slug = 'flow'): Workflow => ({
  version: 1, name: slug, slug, revision: 1,
  nodes: [node('a'), node('b', 160, 80)],
  edges: [],
  settings: { concurrency: 4, max_iterations_per_node: 20 },
})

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
let frames: (() => void)[] = []
let polls: { slug: string; tab: string; session: string; resolve: (c: GestureCommand | null) => void }[]
let acks: { slug: string; tab: string; id: string; status: string }[]
let disconnects: { slug: string; tab: string }[]

beforeEach(() => {
  vi.clearAllMocks()
  props = null
  canvasCamera = undefined
  hit = null
  frames = []
  polls = []
  acks = []
  disconnects = []
  scripted = null
  trainedOn = null
  marks = []
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => frames.push(() => cb(0)))
  vi.stubGlobal('cancelAnimationFrame', () => {})
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    if (this.classList.contains('react-flow')) return new DOMRect(LEFT, TOP, W, H)
    const r = this.dataset.rect?.split(',').map(Number) // a test's own geometry for a box or a dot
    return r ? new DOMRect(r[0], r[1], r[2], r[3]) : new DOMRect(0, 0, 0, 0)
  })
  document.elementFromPoint = vi.fn(() => hit)
  vi.spyOn(gesturesApi, 'poll').mockImplementation(
    (slug, tab, session) =>
      new Promise((resolve) => {
        polls.push({ slug, tab, session, resolve: (command) => resolve({ command }) })
      }),
  )
  vi.spyOn(gesturesApi, 'ack').mockImplementation(async (slug, tab, id, status) => {
    acks.push({ slug, tab, id, status })
  })
  vi.spyOn(gesturesApi, 'disconnect').mockImplementation((slug, tab) => {
    disconnects.push({ slug, tab })
  })
  useWorkflow.setState({ ...useWorkflow.getInitialState(), registry: [info('text')], workflow: workflow(), revision: 1 })
  moveNode = vi.fn(useWorkflow.getState().moveNode)
  useWorkflow.setState({ moveNode })
  useWindows.setState({ openDisplay: vi.fn() })
  useRun.setState({ ...initialRunData() })
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

// ---- the canvas applying moves -------------------------------------------------------------------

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
const moves = (...a: MoveAction[]) => act(() => props!.onMoves!(a))
/** Applies a batch and returns what the canvas told the controller. */
const said = (...a: MoveAction[]): MoveOutcome => {
  let out: unknown
  act(() => {
    out = props!.onMoves!(a)
  })
  return out as MoveOutcome
}
const pointerAt = (held: { x: number; y: number } | null): MoveAction => ({ type: 'pointer', at: held, held })
/** Gives a box its on-screen rectangle (viewport px). */
const placeBox = (id: string, x: number, y: number, w: number, h: number) => {
  flowNode(id).dataset.rect = `${x},${y},${w},${h}`
}
/** A connection dot on a box, as React Flow renders one, centred at (cx, cy) viewport px. */
const addPort = (id: string, port: string, side: 'source' | 'target', cx: number, cy: number) => {
  const el = document.createElement('div')
  el.className = `react-flow__handle ${side}`
  el.dataset.nodeid = id
  el.dataset.handleid = port
  el.dataset.rect = `${cx - 4},${cy - 4},8,8`
  flowNode(id).appendChild(el)
  return el
}
const lastMarks = () => marks[marks.length - 1]
const rectOf = (r: DOMRect | null | undefined) => (r ? [r.x, r.y, r.width, r.height] : null)
const runFrames = () =>
  act(() => {
    const now = frames
    frames = []
    for (const f of now) f()
  })
const shown = (id: string) => flowNode(id).style.transform
const centreButton = () => screen.getByRole('button', { name: 'Centre on focus' })
const view = async (v: { x: number; y: number; zoom: number }) =>
  act(async () => {
    await flow!.setViewport(v)
  })
/** Where a node's centre should land: the canvas centre, at the viewport's zoom. */
const centred = (id: string) => {
  const n = flow!.getNode(id)!
  const { zoom } = flow!.getViewport()
  const w = n.measured?.width ?? n.width ?? 0
  const h = n.measured?.height ?? n.height ?? 0
  return { x: W / 2 - (n.position.x + w / 2) * zoom, y: H / 2 - (n.position.y + h / 2) * zoom }
}

describe('focus and centre on focus', () => {
  it('focus_selects_like_a_click', async () => {
    await canvas()
    act(() => useWorkflow.getState().select('b'))
    hit = flowNode('a')
    await moves({ type: 'focus', at: { x: 0.1, y: 0.2 } })
    expect(document.elementFromPoint).toHaveBeenCalledWith(LEFT + 0.1 * W, TOP + 0.2 * H)
    expect(useWorkflow.getState().selectedId).toBe('a')
    expect(flowNode('a').classList.contains('selected')).toBe(true)
    expect(flowNode('b').classList.contains('selected')).toBe(false)
  })

  it('open opens the focused box, and nothing with no box focused', async () => {
    const wf = workflow()
    useWorkflow.setState({ registry: [info('text'), info('display')], workflow: { ...wf, nodes: [...wf.nodes, { ...node('d', 320, 0), type: 'display' }] } })
    await canvas()
    await moves({ type: 'open' })
    expect(useWindows.getState().openDisplay).not.toHaveBeenCalled()
    hit = flowNode('d')
    await moves({ type: 'focus', at: { x: 0.1, y: 0.2 } }, { type: 'open' })
    expect(useWindows.getState().openDisplay).toHaveBeenCalledWith('d')
  })

  it('a focus over empty canvas changes nothing', async () => {
    await canvas()
    act(() => useWorkflow.getState().select('b'))
    hit = null
    await moves({ type: 'focus', at: { x: 0.1, y: 0.2 } })
    expect(useWorkflow.getState().selectedId).toBe('b')
  })

  it('centre_on_focus_keeps_the_focused_node_centred_and_the_button_toggles_it', async () => {
    await canvas()
    await view({ x: 0, y: 0, zoom: 1.5 })
    expect(centreButton().getAttribute('aria-pressed')).toBe('false')
    hit = flowNode('b')
    await moves({ type: 'focus', at: { x: 0.3, y: 0.3 } })
    expect(flow!.getViewport()).toEqual({ x: 0, y: 0, zoom: 1.5 }) // off: the camera stays

    const rects = () => vi.mocked(HTMLElement.prototype.getBoundingClientRect).mock.contexts.filter((c) => (c as HTMLElement).classList.contains('react-flow')).length
    const before = rects()
    fireEvent.click(centreButton()) // on: the focused node comes to the middle at once
    expect(centreButton().getAttribute('aria-pressed')).toBe('true')
    await waitFor(() => expect(flow!.getViewport().x).toBeCloseTo(centred('b').x))
    expect(flow!.getViewport().y).toBeCloseTo(centred('b').y)
    expect(flow!.getViewport().zoom).toBe(1.5)
    expect(rects() - before).toBe(1) // one path: centred once (each centring measures the canvas), not twice

    hit = flowNode('a') // every focus change centres
    await moves({ type: 'focus', at: { x: 0.1, y: 0.1 } })
    expect(flow!.getViewport().x).toBeCloseTo(centred('a').x)
    expect(flow!.getViewport().y).toBeCloseTo(centred('a').y)

    await moves({ type: 'centreToggle' }) // a move flips it off, the button shows it
    expect(centreButton().getAttribute('aria-pressed')).toBe('false')
    const parked = flow!.getViewport()
    hit = flowNode('b')
    await moves({ type: 'focus', at: { x: 0.3, y: 0.3 } })
    expect(flow!.getViewport()).toEqual(parked)

    await moves({ type: 'centreToggle' }) // and on again, centring the focused node
    expect(centreButton().getAttribute('aria-pressed')).toBe('true')
    await waitFor(() => expect(flow!.getViewport().x).toBeCloseTo(centred('b').x))
  })
})

describe('move drag', () => {
  it('carries the focused node and writes one snapped position on a committed end', async () => {
    await canvas()
    await view({ x: 0, y: 0, zoom: 2 })
    hit = flowNode('a')
    await moves({ type: 'focus', at: { x: 0.1, y: 0.1 } }, { type: 'dragStart', hand: 'right' })
    await moves({ type: 'dragMove', at: { x: 0.1, y: 0.1 } }) // where the hand was when it took hold
    await moves({ type: 'dragMove', at: { x: 0.1 + 41 / W, y: 0.1 + 17 / H } }) // flow (20.5, 8.5) snaps to (24, 8)
    expect(shown('a')).toBe('translate(24px,8px)')
    expect(moveNode).not.toHaveBeenCalled()
    await moves({ type: 'dragEnd', commit: true })
    expect(moveNode).toHaveBeenCalledTimes(1)
    expect(moveNode).toHaveBeenCalledWith('a', { x: 24, y: 8 })
  })

  it('an end that is not committed reverts the preview and writes nothing', async () => {
    await canvas()
    hit = flowNode('a')
    await moves({ type: 'focus', at: { x: 0.1, y: 0.1 } }, { type: 'dragStart', hand: 'right' })
    await moves({ type: 'dragMove', at: { x: 0.1, y: 0.1 } }, { type: 'dragMove', at: { x: 0.2, y: 0.1 } })
    expect(shown('a')).toBe('translate(80px,0px)')
    await moves({ type: 'dragEnd', commit: false })
    expect(shown('a')).toBe('translate(0px,0px)')
    expect(moveNode).not.toHaveBeenCalled()
  })

  it('a focus over empty canvas keeps the focus there was', async () => {
    await canvas()
    hit = flowNode('a')
    await moves({ type: 'focus', at: { x: 0.1, y: 0.1 } })
    hit = null
    expect(said({ type: 'focus', at: { x: 0.5, y: 0.5 } })).toEqual({}) // nothing for the controller's focus
    await moves({ type: 'dragStart', hand: 'right' })
    await moves({ type: 'dragMove', at: { x: 0.5, y: 0.5 } }, { type: 'dragMove', at: { x: 0.6, y: 0.5 } })
    await moves({ type: 'dragEnd', commit: true })
    expect(moveNode).toHaveBeenCalledWith('a', { x: 80, y: 0 })
  })

  it('the grab carries the focused box from anywhere', async () => {
    await canvas()
    hit = flowNode('a')
    await moves({ type: 'focus', at: { x: 0.1, y: 0.1 } })
    hit = null // the hand is far from the box
    expect(said({ type: 'dragStart', hand: 'right' })).toEqual({})
    await moves({ type: 'dragMove', at: { x: 0.95, y: 0.95 } }, { type: 'dragMove', at: { x: 0.95 - 40 / W, y: 0.95 - 16 / H } })
    expect(shown('a')).toBe('translate(-40px,-16px)')
    await moves({ type: 'dragEnd', commit: true })
    expect(moveNode).toHaveBeenCalledTimes(1)
    expect(moveNode).toHaveBeenCalledWith('a', { x: -40, y: -16 })
  })

  it('the Undo button sits beside Centre on focus, is off with nothing to undo, and undoes', async () => {
    const undo = vi.fn()
    await canvas()
    act(() => useWorkflow.setState({ undo, canUndo: false }))
    const button = () => screen.getByRole('button', { name: 'Undo' })
    expect((button() as HTMLButtonElement).disabled).toBe(true)
    act(() => useWorkflow.setState({ canUndo: true }))
    expect((button() as HTMLButtonElement).disabled).toBe(false)
    expect(button().parentElement).toBe(centreButton().parentElement)
    fireEvent.click(button())
    expect(undo).toHaveBeenCalledTimes(1)
  })

  it('Ctrl+Z undoes on the canvas, but not while typing in a field', async () => {
    const undo = vi.fn()
    await canvas()
    act(() => useWorkflow.setState({ undo, canUndo: true }))
    fireEvent.keyDown(window, { key: 'z', ctrlKey: true })
    expect(undo).toHaveBeenCalledTimes(1)
    fireEvent.keyDown(window, { key: 'Z', metaKey: true })
    expect(undo).toHaveBeenCalledTimes(2)
    const field = document.createElement('input')
    document.body.appendChild(field)
    fireEvent.keyDown(field, { key: 'z', ctrlKey: true })
    expect(undo).toHaveBeenCalledTimes(2)
    field.remove()
  })

  it('the undo move undoes', async () => {
    const undo = vi.fn()
    await canvas()
    act(() => useWorkflow.setState({ undo, canUndo: true }))
    await moves({ type: 'undo' })
    expect(undo).toHaveBeenCalledTimes(1)
  })

  it('nothing is carried without a focused node', async () => {
    await canvas()
    await moves({ type: 'dragStart', hand: 'right' }, { type: 'dragMove', at: { x: 0.1, y: 0.1 } }, { type: 'dragMove', at: { x: 0.3, y: 0.3 } })
    await moves({ type: 'dragEnd', commit: true })
    expect(moveNode).not.toHaveBeenCalled()
  })

  it('the_mouse_still_wins_over_a_move_drag', async () => {
    await canvas()
    hit = flowNode('a')
    await moves({ type: 'focus', at: { x: 0.1, y: 0.1 } }, { type: 'dragStart', hand: 'right' })
    await moves({ type: 'dragMove', at: { x: 0.1, y: 0.1 } }, { type: 'dragMove', at: { x: 0.2, y: 0.1 } })
    expect(shown('a')).toBe('translate(80px,0px)')
    fireEvent.pointerDown(document.querySelector('.react-flow__pane')!)
    expect(shown('a')).toBe('translate(0px,0px)')
    await moves({ type: 'dragMove', at: { x: 0.3, y: 0.1 } })
    expect(shown('a')).toBe('translate(0px,0px)')
    await moves({ type: 'dragEnd', commit: true })
    fireEvent.pointerUp(window)
    expect(moveNode).not.toHaveBeenCalled()
  })

  it('the mouse also ends a move zoom', async () => {
    await canvas()
    await view({ x: 0, y: 0, zoom: 1 })
    await moves({ type: 'zoomStart', separation: 0.2, mid: { x: 0.25, y: 0.2 } })
    fireEvent.pointerDown(document.querySelector('.react-flow__pane')!)
    await moves({ type: 'zoomUpdate', separation: 0.4, mid: { x: 0.25, y: 0.2 } })
    runFrames()
    expect(flow!.getViewport().zoom).toBe(1)
    fireEvent.pointerUp(window)
  })
})

describe('the held point: candidates and a focus that stays', () => {
  it('a held point over a box makes it the candidate, and moving off clears it', async () => {
    await canvas()
    placeBox('a', 120, 70, 50, 30)
    hit = flowNode('a')
    await moves(pointerAt({ x: 0.05, y: 0.05 }))
    expect(document.elementFromPoint).toHaveBeenCalledWith(LEFT + 0.05 * W, TOP + 0.05 * H)
    expect(rectOf(lastMarks().candidate)).toEqual([120, 70, 50, 30])
    expect(lastMarks().focusedPort).toBeNull()
    const n = marks.length
    await moves(pointerAt({ x: 0.05, y: 0.05 })) // the same marks are not told again
    expect(marks).toHaveLength(n)
    await moves(pointerAt(null))
    expect(lastMarks().candidate).toBeNull()
  })

  it('the candidate, the focused dot and the wire are drawn where the marks say', async () => {
    await canvas()
    placeBox('a', 120, 70, 50, 30)
    hit = flowNode('a')
    await moves(pointerAt({ x: 0.05, y: 0.05 }))
    const cand = document.querySelector('.gesture-candidate') as HTMLElement
    expect(cand.closest('.gesture-marks')?.getAttribute('aria-hidden')).toBe('true')
    // inside the layer, which sits on the canvas bounds: viewport px minus the bounds' origin
    expect([cand.style.left, cand.style.top, cand.style.width, cand.style.height]).toEqual([`${120 - LEFT}px`, `${70 - TOP}px`, '50px', '30px'])
    await moves(pointerAt(null))
    expect(document.querySelector('.gesture-candidate')).toBeNull()
  })

  it('a held point near a connection dot makes the dot the candidate, not its box', async () => {
    await canvas()
    placeBox('a', 120, 70, 50, 30)
    addPort('a', 'out', 'source', LEFT + 0.05 * W + 12, TOP + 0.05 * H + 6) // ~13 px away
    addPort('b', 'in', 'target', LEFT + 0.05 * W + 30, TOP + 0.05 * H) // 30 px: too far
    hit = flowNode('a')
    await moves(pointerAt({ x: 0.05, y: 0.05 }))
    expect(rectOf(lastMarks().candidate)).toEqual([LEFT + 0.05 * W + 8, TOP + 0.05 * H + 2, 8, 8])
  })

  it('focus focuses the target under the held point and reports its kind', async () => {
    await canvas()
    act(() => useWorkflow.getState().select('b'))
    hit = flowNode('a')
    expect(said({ type: 'focus', at: { x: 0.1, y: 0.2 } })).toEqual({ focus: 'node' })
    expect(useWorkflow.getState().selectedId).toBe('a')
    expect(marks.every((m) => m.focusedPort === null)).toBe(true) // a focused box shows as the selection

    addPort('b', 'in', 'target', LEFT + 0.5 * W, TOP + 0.5 * H)
    hit = flowNode('b')
    expect(said({ type: 'focus', at: { x: 0.5, y: 0.5 } })).toEqual({ focus: 'port' })
    expect(useWorkflow.getState().selectedId).toBe('a') // the selection stays
    expect(rectOf(lastMarks().focusedPort)).toEqual([LEFT + 0.5 * W - 4, TOP + 0.5 * H - 4, 8, 8])
    expect(said({ type: 'open' }, { type: 'remove' })).toEqual({})
    expect(useWorkflow.getState().workflow!.nodes.map((n) => n.id)).toEqual(['a', 'b'])
  })

  it('the focused thing is not also the candidate: its blink stops when it is focused', async () => {
    await canvas()
    placeBox('a', 120, 70, 50, 30)
    addPort('a', 'out', 'source', 300, 200)
    hit = flowNode('a')
    const dot = { x: (300 - LEFT) / W, y: (200 - TOP) / H }
    await moves(pointerAt(dot))
    expect(rectOf(lastMarks().candidate)).toEqual([296, 196, 8, 8])
    // focused while still held (the grace): the dot shows as focused, not blinking
    await moves(pointerAt(dot), { type: 'focus', at: dot })
    expect(lastMarks()).toMatchObject({ candidate: null, focusedPort: expect.anything() })
    await moves(pointerAt(dot))
    expect(lastMarks().candidate).toBeNull()
    // a box focused while held: no blink on it either
    await moves(pointerAt({ x: 0.05, y: 0.05 }), { type: 'focus', at: { x: 0.05, y: 0.05 } })
    expect(lastMarks().candidate).toBeNull()
    // another thing held blinks as before
    await moves(pointerAt(dot))
    expect(rectOf(lastMarks().candidate)).toEqual([296, 196, 8, 8])
  })

  it('the session end clears the marks and the focus: nothing is focused on either side after', async () => {
    await canvas()
    placeBox('a', 120, 70, 50, 30)
    addPort('b', 'in', 'target', LEFT + 0.5 * W, TOP + 0.5 * H)
    hit = flowNode('b')
    expect(said({ type: 'focus', at: { x: 0.5, y: 0.5 } })).toEqual({ focus: 'port' })
    hit = flowNode('a')
    await moves(pointerAt({ x: 0.05, y: 0.05 }))
    expect(document.querySelector('.gesture-candidate')).not.toBeNull()
    expect(document.querySelector('.gesture-focus-port')).not.toBeNull()
    // what the controller's reset gives
    expect(said({ type: 'pointer', at: null, held: null }, { type: 'sessionEnd' })).toEqual({ focus: null })
    expect(lastMarks()).toEqual({ candidate: null, focusedPort: null, wire: null })
    expect(document.querySelector('.gesture-marks')).toBeNull()
    // the next session's controller starts with nothing focused, and so does the canvas
    expect(said({ type: 'dragStart', hand: 'right' })).toEqual({ dragEnded: true })
    hit = flowNode('a')
    said({ type: 'focus', at: { x: 0.05, y: 0.05 } })
    expect(said({ type: 'sessionEnd' })).toEqual({ focus: null })
    expect(said({ type: 'remove' })).toEqual({})
    expect(useWorkflow.getState().workflow!.nodes.map((n) => n.id)).toEqual(['a', 'b'])
  })

  it('open opens the focused box; remove removes it and clears the focus', async () => {
    const wf = workflow()
    useWorkflow.setState({ registry: [info('text'), info('display')], workflow: { ...wf, nodes: [...wf.nodes, { ...node('d', 320, 0), type: 'display' }] } })
    await canvas()
    hit = flowNode('d')
    await moves({ type: 'focus', at: { x: 0.1, y: 0.2 } })
    hit = null
    await moves({ type: 'open' })
    expect(useWindows.getState().openDisplay).toHaveBeenCalledWith('d')
    expect(said({ type: 'remove' })).toEqual({ focus: null })
    expect(useWorkflow.getState().workflow!.nodes.map((n) => n.id)).toEqual(['a', 'b'])
    expect(said({ type: 'dragStart', hand: 'right' })).toEqual({ dragEnded: true })
  })

  it('remove of the goal box does nothing and keeps the focus', async () => {
    const wf = workflow()
    useWorkflow.setState({ registry: [info('text'), info('goal')], workflow: { ...wf, nodes: [...wf.nodes, { ...node('g', 320, 0), type: 'goal' }] } })
    await canvas()
    hit = flowNode('g')
    await moves({ type: 'focus', at: { x: 0.1, y: 0.2 } })
    expect(said({ type: 'remove' })).toEqual({})
    expect(said({ type: 'pointer', at: null, held: null })).toEqual({})
    expect(useWorkflow.getState().workflow!.nodes.map((n) => n.id)).toContain('g')
    expect(said({ type: 'dragStart', hand: 'right' })).toEqual({}) // still focused: it carries
  })

  it('remove inside an open box does nothing and keeps the focus', () => {
    // An open box's canvas refuses removal (BoxView's remove does nothing); the focus stays on it.
    const el = document.createElement('div')
    const box = document.createElement('div')
    box.className = 'react-flow__node'
    box.dataset.id = 'inner'
    el.appendChild(box)
    document.body.appendChild(el)
    const remove = vi.fn()
    const open = vi.fn()
    const inner: GestureCanvas = {
      element: () => el,
      nodeAt: () => ({ id: 'inner', grab: true }),
      targetAt: () => ({ kind: 'node', id: 'inner' }),
      rectOf: () => new DOMRect(1, 2, 3, 4),
      ports: () => [],
      canWire: () => false,
      wire: () => false,
      select: () => {},
      focus: () => {},
      open,
      remove,
      movable: () => null,
      preview: () => {},
      commit: () => {},
      getViewport: () => ({ x: 0, y: 0, zoom: 1 }),
      setViewport: () => {},
      centreOn: () => {},
      zoomLimits: () => ({ min: 0.5, max: 2 }),
      screenToFlow: (p) => p,
    }
    const applier = createGestureApplier()
    const b = { left: 0, top: 0, width: 100, height: 100 }
    expect(applier.applyMoves([{ type: 'focus', at: { x: 0.5, y: 0.5 } }], inner, b)).toEqual({ focus: 'node' })
    expect(applier.applyMoves([{ type: 'remove' }], inner, b)).toEqual({})
    expect(remove).toHaveBeenCalledWith('inner')
    applier.applyMoves([{ type: 'open' }], inner, b)
    expect(open).toHaveBeenCalledWith('inner')
    el.remove()
  })

  it('the canvas tells the controller when the focus goes by itself', async () => {
    await canvas()
    hit = flowNode('a')
    await moves({ type: 'focus', at: { x: 0.1, y: 0.1 } })
    act(() => useWorkflow.getState().removeNode('a')) // the mouse deleted it
    expect(said(pointerAt(null))).toEqual({ focus: null })
    expect(said(pointerAt(null))).toEqual({})
  })

  it('abort drops the focus and the next outcome says so', () => {
    const inner = { targetAt: () => ({ kind: 'node', id: 'x' }), rectOf: () => new DOMRect(0, 0, 1, 1), focus: () => {} } as unknown as GestureCanvas
    const applier = createGestureApplier()
    const b = { left: 0, top: 0, width: 100, height: 100 }
    applier.applyMoves([{ type: 'focus', at: { x: 0.5, y: 0.5 } }], inner, b)
    applier.abort()
    expect(applier.applyMoves([{ type: 'pointer', at: null, held: null }], inner, b)).toEqual({ focus: null })
    expect(applier.applyMoves([{ type: 'pointer', at: null, held: null }], inner, b)).toEqual({})
  })

  it('a focus while the real pointer is down keeps the focus and says nothing', async () => {
    await canvas()
    hit = flowNode('a')
    await moves({ type: 'focus', at: { x: 0.1, y: 0.1 } })
    fireEvent.pointerDown(document.querySelector('.react-flow__pane')!)
    hit = flowNode('b')
    expect(said({ type: 'focus', at: { x: 0.3, y: 0.3 } })).toEqual({})
    fireEvent.pointerUp(window)
    expect(useWorkflow.getState().selectedId).toBe('a')
  })
})

describe('wiring by gesture', () => {
  const port = (name: string, type: string, many = false) => ({ name, type, required: false, many })
  const typed = (name: string, inputs: ReturnType<typeof port>[], outputs: ReturnType<typeof port>[]): NodeTypeInfo => ({
    ...info(name), inputs, outputs,
  })
  let connect: Mock<(edge: { source: string; source_port: string; target: string; target_port: string }) => boolean>
  /** a: an output `out` (text); b: an input `in` (text); c: an input `in` (number); d: another text output. */
  const wiring = async (edges: Workflow['edges'] = []) => {
    const wf = workflow()
    useWorkflow.setState({
      registry: [info('text'), typed('src', [], [port('out', 'text')]), typed('sink', [port('in', 'text')], []), typed('num', [port('in', 'number')], [])],
      workflow: {
        ...wf,
        nodes: [
          { ...node('a'), type: 'src' },
          { ...node('b', 300, 0), type: 'sink' },
          { ...node('c', 300, 200), type: 'num' },
          { ...node('d', 0, 200), type: 'src' },
        ],
        edges,
      },
    })
    connect = vi.fn(useWorkflow.getState().connect)
    useWorkflow.setState({ connect })
    await canvas()
  }
  /** Gives a box's real connection dot its centre (cx, cy) in viewport px. */
  const placePort = (id: string, name: string, side: 'source' | 'target', cx: number, cy: number) => {
    const el = [...document.querySelectorAll<HTMLElement>('.react-flow__handle')].find(
      (h) => h.dataset.nodeid === id && h.dataset.handleid === name && h.classList.contains(side),
    )
    expect(el).toBeTruthy()
    el!.dataset.rect = `${cx - 4},${cy - 4},8,8`
  }
  /** Frame point for a viewport point. */
  const at = (x: number, y: number) => ({ x: (x - LEFT) / W, y: (y - TOP) / H })
  /** Focuses the dot centred at (x, y) and takes hold, the hand at frame (0.5, 0.5). */
  const pullFrom = async (node: string, x: number, y: number) => {
    hit = flowNode(node)
    expect(said({ type: 'focus', at: at(x, y) })).toEqual({ focus: 'port' })
    expect(said({ type: 'dragStart', hand: 'right' })).toEqual({})
    await moves({ type: 'dragMove', at: { x: 0.5, y: 0.5 } })
  }
  /** Moves the hand so the wire end is displaced (dx, dy) px from where it took hold. */
  const pull = (dx: number, dy: number) => moves({ type: 'dragMove', at: { x: 0.5 + dx / W, y: 0.5 + dy / H } })

  it('a focused output pulled by the hand draws a wire that follows the displacement', async () => {
    await wiring()
    placePort('a', 'out', 'source', 260, 350)
    await pullFrom('a', 260, 350)
    expect(lastMarks().wire).toEqual({ from: { x: 260, y: 350 }, to: { x: 260, y: 350 }, lit: null })
    await moves({ type: 'dragMove', at: { x: 0.6, y: 0.45 } })
    const w = lastMarks().wire!
    expect(w.from).toEqual({ x: 260, y: 350 })
    expect(w.to.x).toBeCloseTo(260 + 0.1 * W)
    expect(w.to.y).toBeCloseTo(350 - 0.05 * H)
    expect(w.lit).toBeNull()
  })

  it('the nearest port that can take the wire, within 60 px, lights up', async () => {
    await wiring()
    placePort('a', 'out', 'source', 260, 350)
    placePort('b', 'in', 'target', 470, 350)
    placePort('c', 'in', 'target', 445, 350) // nearer, but a number input
    await pullFrom('a', 260, 350)
    await pull(190, 0) // the end at (450, 350): c 5 px, b 20 px
    expect(rectOf(lastMarks().wire!.lit)).toEqual([466, 346, 8, 8])
    await pull(470 + 61 - 260, 0) // 61 px past b
    expect(lastMarks().wire!.lit).toBeNull()
    await pull(470 + 59 - 260, 0)
    expect(rectOf(lastMarks().wire!.lit)).toEqual([466, 346, 8, 8])
  })

  it('the focused dot and the wire are drawn where the marks say', async () => {
    await wiring()
    placePort('a', 'out', 'source', 260, 350)
    placePort('b', 'in', 'target', 470, 350)
    hit = flowNode('a')
    expect(said({ type: 'focus', at: at(260, 350) })).toEqual({ focus: 'port' })
    const ring = document.querySelector('.gesture-focus-port') as HTMLElement
    expect([ring.style.left, ring.style.top, ring.style.width]).toEqual([`${256 - LEFT}px`, `${346 - TOP}px`, '8px'])

    expect(said({ type: 'dragStart', hand: 'right' })).toEqual({})
    await moves({ type: 'dragMove', at: { x: 0.5, y: 0.5 } })
    await moves({ type: 'dragMove', at: { x: 0.5 + 200 / W, y: 0.5 + 10 / H } })
    const line = document.querySelector('.gesture-wire') as SVGLineElement
    expect([line.getAttribute('x1'), line.getAttribute('y1')]).toEqual([`${260 - LEFT}`, `${350 - TOP}`])
    expect(Number(line.getAttribute('x2'))).toBeCloseTo(460 - LEFT)
    expect(Number(line.getAttribute('y2'))).toBeCloseTo(360 - TOP)
    const lit = document.querySelector('.gesture-wire-lit') as HTMLElement
    expect([lit.style.left, lit.style.top, lit.style.width]).toEqual([`${466 - LEFT}px`, `${346 - TOP}px`, '8px'])
    await moves({ type: 'dragEnd', commit: false })
    expect(document.querySelector('.gesture-wire')).toBeNull()
    expect(document.querySelector('.gesture-wire-lit')).toBeNull()
  })

  it('release over a lit port connects through the store, once', async () => {
    await wiring()
    placePort('a', 'out', 'source', 260, 350)
    placePort('b', 'in', 'target', 470, 350)
    await pullFrom('a', 260, 350)
    await pull(200, 10)
    expect(lastMarks().wire!.lit).not.toBeNull()
    await moves({ type: 'dragEnd', commit: true })
    expect(connect).toHaveBeenCalledTimes(1)
    expect(connect).toHaveBeenCalledWith({ source: 'a', source_port: 'out', target: 'b', target_port: 'in' })
    expect(useWorkflow.getState().workflow!.edges.map((e) => e.id)).toEqual(['a:out->b:in'])
    expect(lastMarks().wire).toBeNull()
    await moves({ type: 'dragEnd', commit: true })
    expect(connect).toHaveBeenCalledTimes(1)
  })

  it('release with nothing lit makes no edge', async () => {
    await wiring()
    placePort('a', 'out', 'source', 260, 350)
    placePort('b', 'in', 'target', 470, 350)
    await pullFrom('a', 260, 350)
    await pull(100, 0)
    await moves({ type: 'dragEnd', commit: true })
    expect(connect).not.toHaveBeenCalled()
    expect(useWorkflow.getState().workflow!.edges).toEqual([])
    expect(lastMarks().wire).toBeNull()
  })

  it('an end that is not committed makes no edge, even over a lit port', async () => {
    await wiring()
    placePort('a', 'out', 'source', 260, 350)
    placePort('b', 'in', 'target', 470, 350)
    await pullFrom('a', 260, 350)
    await pull(210, 0)
    await moves({ type: 'dragEnd', commit: false })
    expect(connect).not.toHaveBeenCalled()
    expect(lastMarks().wire).toBeNull()
  })

  it('pulling from an input looks for outputs and connects the right way round', async () => {
    await wiring()
    placePort('a', 'out', 'source', 260, 350)
    placePort('b', 'in', 'target', 470, 350)
    placePort('c', 'in', 'target', 280, 350) // an input beside the output: never a match for an input
    await pullFrom('b', 470, 350)
    await pull(-200, 0)
    expect(rectOf(lastMarks().wire!.lit)).toEqual([256, 346, 8, 8])
    await moves({ type: 'dragEnd', commit: true })
    expect(connect).toHaveBeenCalledWith({ source: 'a', source_port: 'out', target: 'b', target_port: 'in' })
    expect(useWorkflow.getState().workflow!.edges.map((e) => e.id)).toEqual(['a:out->b:in'])
  })

  it('a taken single input never lights up', async () => {
    await wiring([{ id: 'd:out->b:in', source: 'd', source_port: 'out', target: 'b', target_port: 'in', kind: 'data', back: false }])
    placePort('a', 'out', 'source', 260, 350)
    placePort('b', 'in', 'target', 470, 350)
    await pullFrom('a', 260, 350)
    await pull(210, 0)
    expect(lastMarks().wire!.lit).toBeNull()
    await moves({ type: 'dragEnd', commit: true })
    expect(connect).not.toHaveBeenCalled()
  })

  it('the mouse ends a wire, and the controller hears the drag ended', async () => {
    await wiring()
    placePort('a', 'out', 'source', 260, 350)
    placePort('b', 'in', 'target', 470, 350)
    await pullFrom('a', 260, 350)
    await pull(210, 0)
    fireEvent.pointerDown(document.querySelector('.react-flow__pane')!)
    expect(lastMarks().wire).toBeNull()
    expect(said({ type: 'dragMove', at: { x: 0.6, y: 0.5 } })).toEqual({ dragEnded: true })
    expect(said({ type: 'dragEnd', commit: true })).toEqual({})
    fireEvent.pointerUp(window)
    expect(connect).not.toHaveBeenCalled()
  })
})

describe('real input wins over moves', () => {
  it('a focus, select or open is ignored while the real pointer is down', async () => {
    await canvas()
    act(() => useWorkflow.getState().select('b'))
    hit = flowNode('a')
    fireEvent.pointerDown(document.querySelector('.react-flow__pane')!)
    await moves({ type: 'focus', at: { x: 0.1, y: 0.1 } }, { type: 'select', at: { x: 0.1, y: 0.1 } }, { type: 'open' })
    expect(useWorkflow.getState().selectedId).toBe('b')
    fireEvent.pointerUp(window)
    await moves({ type: 'focus', at: { x: 0.1, y: 0.1 } })
    expect(useWorkflow.getState().selectedId).toBe('a')
  })

  it('a key pressed on the canvas ends a move drag, reverted', async () => {
    await canvas()
    hit = flowNode('a')
    await moves({ type: 'focus', at: { x: 0.1, y: 0.1 } }, { type: 'dragStart', hand: 'right' })
    await moves({ type: 'dragMove', at: { x: 0.1, y: 0.1 } }, { type: 'dragMove', at: { x: 0.2, y: 0.1 } })
    expect(shown('a')).toBe('translate(80px,0px)')
    fireEvent.keyDown(document.querySelector('.react-flow__pane')!, { key: 'a' })
    expect(shown('a')).toBe('translate(0px,0px)')
    await moves({ type: 'dragEnd', commit: true })
    expect(moveNode).not.toHaveBeenCalled()
  })
})

describe('move zoom and pan', () => {
  it('move_zoom_keeps_the_midpoint_and_clamps', async () => {
    await canvas()
    await view({ x: 0, y: 0, zoom: 1 })
    // the midpoint (200, 100) px of the canvas, the hands 0.25 apart
    await moves({ type: 'zoomStart', separation: 0.25, mid: { x: 200 / W, y: 100 / H } })
    await moves({ type: 'zoomUpdate', separation: 0.3, mid: { x: 210 / W, y: 105 / H } })
    await moves({ type: 'zoomUpdate', separation: 0.375, mid: { x: 220 / W, y: 110 / H } })
    expect(frames).toHaveLength(1) // one viewport write per frame
    runFrames()
    const v = flow!.getViewport()
    expect(v.zoom).toBeCloseTo(1.5)
    const under = flow!.screenToFlowPosition({ x: LEFT + 220, y: TOP + 110 }, { snapToGrid: false })
    expect(under.x).toBeCloseTo(200)
    expect(under.y).toBeCloseTo(100)

    await moves({ type: 'zoomUpdate', separation: 2.5, mid: { x: 220 / W, y: 110 / H } })
    runFrames()
    expect(flow!.getViewport().zoom).toBe(2)
    await moves({ type: 'zoomUpdate', separation: 0.01, mid: { x: 220 / W, y: 110 / H } })
    runFrames()
    expect(flow!.getViewport().zoom).toBe(0.5)
    await moves({ type: 'zoomEnd' })
    expect(moveNode).not.toHaveBeenCalled()
  })

  it('a move pan shifts the viewport by the hand travel', async () => {
    await canvas()
    await view({ x: 10, y: 20, zoom: 1 })
    await moves({ type: 'pan', dx: 0.1, dy: -0.05 })
    expect(flow!.getViewport()).toEqual({ x: 10 + 0.1 * W, y: 20 - 0.05 * H, zoom: 1 })
  })
})

describe('a pinch while moves are linked', () => {
  const pinchDrag = (linked: string[]): MoveAction[] => [
    { type: 'pinch', linked, actions: [{ type: 'pinchStart', hand: 'h1', x: 10, y: 10 }] },
    { type: 'pinch', linked, actions: [{ type: 'dragStart', hand: 'h1', x: 23, y: 10, originX: 10, originY: 10 }] },
    { type: 'pinch', linked, actions: [{ type: 'dragMove', hand: 'h1', x: 50, y: 10, dx: 40, dy: 0 }] },
  ]
  it('drops the node drag when start_drag has a move, keeps it when it has none', async () => {
    await canvas()
    hit = flowNode('a')
    await moves(...pinchDrag(['start_drag']))
    expect(shown('a')).toBe('translate(0px,0px)')
    await moves(...pinchDrag([]))
    expect(shown('a')).toBe('translate(40px,0px)')
  })
})

// ---- the session -----------------------------------------------------------------------------------

describe('stepWorkflow', () => {
  const rows = (...slugs: string[]) =>
    slugs.map((slug) => ({ slug, operator: false, run: null })) as unknown as WorkflowListItem[]
  it('the picker and the move order share one live test', () => {
    const raw = rows('a', 'b', 'c')
    raw[1] = { ...raw[1], operator: true }
    raw[2] = { ...raw[2], run: 'running' }
    expect(raw.map(isLiveWorkflow)).toEqual([false, true, true])
    expect(pickerOrder(raw).map((r) => r.slug)).toEqual(['b', 'c', 'a'])
  })

  it('follows the picker order: a live workflow in the middle of the raw list comes first', async () => {
    const raw = rows('a', 'b', 'c', 'd')
    raw[2] = { ...raw[2], run: 'running' } // c is live: the picker shows c, a, b, d
    vi.spyOn(api, 'workflows').mockResolvedValue(raw)
    expect(await stepWorkflow('c', 1)).toBe('a')
    expect(await stepWorkflow('c', -1)).toBeNull() // the live one is the start of the order
    expect(await stepWorkflow('a', -1)).toBe('c')
    expect(await stepWorkflow('b', 1)).toBe('d')
    expect(await stepWorkflow('d', 1)).toBeNull() // the end of the order, not of the raw list
  })

  it('opens the neighbour in the sidebar order and never wraps', async () => {
    vi.spyOn(api, 'workflows').mockResolvedValue(rows('a', 'b', 'c'))
    expect(await stepWorkflow('b', 1)).toBe('c')
    expect(await stepWorkflow('b', -1)).toBe('a')
    expect(await stepWorkflow('c', 1)).toBeNull()
    expect(await stepWorkflow('a', -1)).toBeNull()
    expect(await stepWorkflow('gone', 1)).toBeNull()
  })
})

const hand0: TrackerHand[] = []
/** A hand with thumb and index tips at (x, y) in camera coordinates, meeting when closed (a pinch). */
const handAt = (x: number, y: number, closed: boolean): TrackerHand => {
  const lm = Array.from({ length: 21 }, () => ({ x, y }))
  lm[0] = { x, y: y + 0.2 }
  const half = closed ? 0.005 : 0.08
  lm[4] = { x: x - half, y }
  lm[8] = { x: x + half, y }
  return { landmarks: lm }
}
const flush = () => act(async () => void (await vi.advanceTimersByTimeAsync(0)))
const advance = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)))

describe('a gestures session driven by moves', () => {
  let rawBody: RawBody
  let detach: Mock<() => void>
  let tracker: { detect: Mock<(v: HTMLVideoElement, t: number) => RawBody>; close: Mock<() => void> }
  let camera: CameraDeps
  let frameCbs: (() => void)[]
  let listing: Promise<MoveList> | null
  let onActions: Mock<(a: GestureAction[]) => void>
  let onMoves: Mock<(a: MoveAction[]) => void>

  const LINKS = { pause: 'mp', resume: 'mr', change_workflow: 'mw' }
  const summary = (id: string) => ({ id, name: id, place: 'desktop' as const, created_at: 1764000000.5, example_count: 1 })
  const poseWith = (x: number) => ({
    // shoulders 0.2 apart; the wrists at x
    pose: Array.from({ length: 33 }, (_, i) => ({ x: i === 15 || i === 16 ? x : i === 11 ? 0.4 : i === 12 ? 0.6 : 0.5, y: 0.5, z: 0, visibility: 1 })),
    world: null,
    hands: hand0,
  })

  function Host() {
    const slug = useWorkflow((s) => s.workflow?.slug) ?? 'b'
    return <CanvasGestures slug={slug} bounds={{ left: LEFT, top: TOP, width: W, height: H }} onActions={onActions} onMoves={onMoves} camera={camera} />
  }

  beforeEach(() => {
    vi.useFakeTimers()
    // a paint comes at once in these sessions (the paint test below takes it over)
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => queueMicrotask(() => cb(0)))
    frameCbs = []
    detach = vi.fn()
    rawBody = poseWith(0.5)
    tracker = { detect: vi.fn(() => rawBody), close: vi.fn() }
    camera = {
      getUserMedia: vi.fn(async () => ({ getTracks: () => [{ stop: vi.fn(), addEventListener: vi.fn() }] }) as unknown as MediaStream),
      loadRuntime: async () => 'runtime',
      loadTracker: async () => tracker as unknown as CameraTracker,
      attachVideo: async () => ({ video: { videoWidth: 640, videoHeight: 480 } as HTMLVideoElement, detach }),
      requestFrame: (_v, cb) => {
        frameCbs.push(cb)
        return () => {
          frameCbs = frameCbs.filter((f) => f !== cb)
        }
      },
      now: () => Date.now(),
      cameraPermission: async () => null,
    }
    listing = null
    onActions = vi.fn()
    onMoves = vi.fn()
    vi.spyOn(movesApi, 'list').mockImplementation(
      () =>
        listing ??
        Promise.resolve({
          functions: [],
          moves: ['mp', 'mr', 'mw'].map(summary),
          links: { desktop: LINKS, mobile: {} },
          idle: { desktop: true, mobile: false },
        }),
    )
    vi.spyOn(movesApi, 'get').mockImplementation(async (id) => ({
      ...summary(id),
      examples: [{ frames: [{ t: 0, pose: Array(132).fill(0.25), world: null, hands: [] }], aspect: 2 }, { frames: [] }],
    }))
    vi.spyOn(movesApi, 'idle').mockResolvedValue({ frames: [{ t: 0, pose: null, world: Array(99).fill(0.5), hands: [] }] })
    vi.spyOn(api, 'workflows').mockResolvedValue(['a', 'b', 'c'].map((slug) => ({ slug })) as unknown as WorkflowListItem[])
    vi.spyOn(api, 'runs').mockResolvedValue([])
    useWorkflow.setState({
      workflow: workflow('b'),
      open: vi.fn(async (slug: string) => void useWorkflow.setState({ workflow: workflow(slug) })),
    })
  })

  const answer = async (command: GestureCommand | null) => {
    const p = polls.shift()
    if (!p) throw new Error('no poll in flight')
    await act(async () => {
      p.resolve(command)
      await vi.advanceTimersByTimeAsync(0)
    })
    return p
  }
  /** One video frame, 100 ms after the last; the matcher answers `match` for it. */
  const frame = async (match: MoveMatch | null = null) => {
    scripted = match
    await advance(100)
    await act(async () => {
      const cbs = frameCbs
      frameCbs = []
      cbs.forEach((cb) => cb())
      await vi.advanceTimersByTimeAsync(0)
    })
  }
  const start = async () => {
    render(<Host />)
    await flush()
    await answer({ id: 'c1', action: 'start' })
    await flush()
  }
  const resume = () => frame({ moveId: 'mr', hand: null, at: null, fromT: null })
  /** The wrists travel across the image, then the change-workflow move fires. */
  const pushAcross = async (from: number, to: number) => {
    for (let i = 0; i <= 5; i++) {
      rawBody = poseWith(from + ((to - from) * i) / 5)
      await frame()
    }
    await frame({ moveId: 'mw', hand: null, at: null, fromT: null })
  }

  it('learns the desktop moves once the camera is up, from Float32Array frames with their aspect', async () => {
    let release!: (l: MoveList) => void
    listing = new Promise((r) => (release = r))
    render(<Host />)
    await flush()
    await answer({ id: 'c1', action: 'start' })
    await flush()
    expect(screen.getByText('Learning your moves…')).toBeTruthy()
    await frame({ moveId: 'mr', hand: null, at: null, fromT: null }) // nothing acts until training ends
    expect(screen.getByText('Learning your moves…')).toBeTruthy()
    release({ functions: [], moves: ['mp', 'mr', 'mw'].map(summary), links: { desktop: LINKS, mobile: {} }, idle: { desktop: true, mobile: false } })
    await flush()
    expect(screen.getByText(/^Paused — do your Resume move/)).toBeTruthy()
    expect(trainedOn!.moves.map((m) => m.id)).toEqual(['mp', 'mr', 'mw'])
    const f = trainedOn!.moves[0].examples[0][0] as { pose: Float32Array; aspect: number }
    expect(f.pose).toBeInstanceOf(Float32Array)
    expect(f.aspect).toBe(2)
    expect((trainedOn!.moves[0].examples[1] as unknown[]).length).toBe(0)
    expect((trainedOn!.idle as { aspect: number }[])[0].aspect).toBeCloseTo(4 / 3) // none stored: the default
    await resume()
    expect(screen.getByText(/^Gestures on/)).toBeTruthy()
  })

  it('training waits for a paint, so "Learning your moves…" shows before the main thread is busy', async () => {
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => frames.push(() => cb(0)))
    render(<Host />)
    await flush()
    await answer({ id: 'c1', action: 'start' })
    await flush()
    await advance(50)
    expect(screen.getByText('Learning your moves…')).toBeTruthy()
    expect(trainedOn).toBeNull() // no frame painted yet
    runFrames()
    await flush()
    expect(trainedOn).not.toBeNull()
    expect(screen.getByText(/^Paused — do your Resume move/)).toBeTruthy()
  })

  it('a training run that finishes after the session closed is dropped', async () => {
    let release!: (l: MoveList) => void
    listing = new Promise((r) => (release = r))
    render(<Host />)
    await flush()
    await answer({ id: 'c1', action: 'start' })
    await flush()
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
    await flush()
    release({ functions: [], moves: ['mp', 'mr'].map(summary), links: { desktop: LINKS, mobile: {} }, idle: { desktop: false, mobile: false } })
    await flush()
    expect(trainedOn).toBeNull()
    expect(screen.queryByText(/^Paused — do your Resume move/)).toBeNull()
  })

  it('a_workflow_move_opens_the_sidebar_neighbour_and_keeps_the_camera_on', async () => {
    await start()
    await resume()
    await advance(1000)
    const first = polls[polls.length - 1] // the poll in flight
    expect(first.slug).toBe('b')
    await pushAcross(0.2, 0.7) // mirrored x falls: the next workflow
    expect(useWorkflow.getState().workflow!.slug).toBe('c')
    expect(window.location.search).toContain('workflow=c')
    expect(tracker.close).not.toHaveBeenCalled()
    expect(detach).not.toHaveBeenCalled()
    expect(screen.getByText(/^Gestures on/)).toBeTruthy()
    expect(disconnects).toEqual([{ slug: 'b', tab: first.tab }]) // the old workflow's lease only
    // the in-flight poll of the old slug is answered, the next one is under the new slug, same tab
    await answer(null)
    await advance(1000)
    const next = polls[polls.length - 1]
    expect(next.slug).toBe('c')
    expect(next.tab).toBe(first.tab)
    expect(next.session).toBe('active')
    expect(acks.some((a) => a.status === 'stopped')).toBe(false)
  })

  describe('on the real canvas, the controller hears what the canvas did', () => {
    // claw: focus, cw: start the drag, ccw: drop it. The owner's right wrist (pose 16) is on the
    // camera image's left; a hand next to it is the right hand.
    const DRAG_LINKS = { pause: 'mp', resume: 'mr', focus: 'mclaw', start_drag: 'mcw', stop_drag: 'mccw' }
    const handX = (x: number) => ({
      pose: Array.from({ length: 33 }, (_, i) => ({ x: i === 16 ? x : i === 15 ? 0.8 : i === 11 ? 0.6 : i === 12 ? 0.4 : 0.5, y: 0.5, z: 0, visibility: 1 })),
      world: null,
      hands: [handAt(x, 0.5, false)],
    })
    /** The pointing finger holds still (POINT_HOLD_MS and more), then the claw focuses there. */
    const claw = async () => {
      for (let i = 0; i < 7; i++) await frame()
      await frame({ moveId: 'mclaw', hand: 'right', at: { x: 0.1, y: 0.1 }, fromT: null })
    }
    const cw = () => frame({ moveId: 'mcw', hand: 'right', at: { x: 0.1, y: 0.1 }, fromT: null })
    const ccw = () => frame({ moveId: 'mccw', hand: 'right', at: { x: 0.1, y: 0.1 }, fromT: null })
    const onCanvas = async () => {
      listing = Promise.resolve({
        functions: [],
        moves: ['mp', 'mr', 'mclaw', 'mcw', 'mccw'].map(summary),
        links: { desktop: DRAG_LINKS, mobile: {} },
        idle: { desktop: false, mobile: false },
      })
      canvasCamera = camera
      rawBody = handX(0.3)
      render(
        <ReactFlowProvider>
          <Canvas />
          <Probe />
        </ReactFlowProvider>,
      )
      await flush()
      await answer({ id: 'c1', action: 'start' })
      await flush()
      await resume()
      expect(screen.getByText(/^Gestures on/)).toBeTruthy()
    }
    const carryTo = async (x: number) => {
      for (const at of [0.3, (0.3 + x) / 2, x]) {
        rawBody = handX(at)
        await frame()
      }
    }

    it('a focus over empty canvas does not arm the drag: the next focus on a box and turn carry it', async () => {
      await onCanvas()
      hit = null
      await claw() // nothing there
      await cw() // nothing focused: no drag
      hit = flowNode('a')
      await claw()
      expect(useWorkflow.getState().selectedId).toBe('a')
      await cw()
      await carryTo(0.2) // mirrored x grows: the box goes right
      expect(shown('a')).not.toBe('translate(0px,0px)')
      await ccw()
      expect(moveNode).toHaveBeenCalledTimes(1)
      expect(moveNode.mock.calls[0][0]).toBe('a')
      expect(moveNode.mock.calls[0][1].x).toBeGreaterThan(0)
    })

    it('after the mouse interrupts a move drag, a new focus and turn work', async () => {
      await onCanvas()
      hit = flowNode('a')
      await claw()
      await cw()
      await carryTo(0.2)
      expect(shown('a')).not.toBe('translate(0px,0px)')
      fireEvent.pointerDown(document.querySelector('.react-flow__pane')!)
      fireEvent.pointerUp(window)
      expect(shown('a')).toBe('translate(0px,0px)')
      rawBody = handX(0.3)
      await frame()
      hit = flowNode('b')
      await claw()
      expect(useWorkflow.getState().selectedId).toBe('b')
      await cw()
      await carryTo(0.2)
      expect(shown('b')).not.toBe('translate(160px,80px)')
      await ccw()
      expect(moveNode).toHaveBeenCalledTimes(1) // never 'a': its carry was ended by the mouse
      expect(moveNode.mock.calls[0][0]).toBe('b')
      expect(moveNode.mock.calls[0][1].x).toBeGreaterThan(160)
    })
  })

  it('a push the other way opens the previous workflow', async () => {
    await start()
    await resume()
    await pushAcross(0.7, 0.2)
    expect(useWorkflow.getState().workflow!.slug).toBe('a')
  })

  it.each([
    ['last', 'c', 0.2, 0.7],
    ['first', 'a', 0.7, 0.2],
  ])('at_the_first_or_last_workflow_nothing_happens (%s)', async (_end, slug, from, to) => {
    useWorkflow.setState({ workflow: workflow(slug) })
    await start()
    await resume()
    await pushAcross(from, to) // past the end of the sidebar
    expect(useWorkflow.getState().workflow!.slug).toBe(slug)
    expect(useWorkflow.getState().open).not.toHaveBeenCalled()
    expect(tracker.close).not.toHaveBeenCalled()
    expect(screen.getByText(/^Gestures on/)).toBeTruthy()
    expect(disconnects).toEqual([])
  })

  it('changing_workflow_any_other_way_still_ends_the_session', async () => {
    await start()
    await resume()
    await advance(1000)
    const first = polls[polls.length - 1] // the poll in flight
    act(() => useWorkflow.setState({ workflow: workflow('c') })) // the sidebar, a link
    await flush()
    expect(tracker.close).toHaveBeenCalled()
    expect(disconnects).toContainEqual({ slug: 'b', tab: first.tab })
    const fresh = polls[polls.length - 1]
    expect(fresh.slug).toBe('c')
    expect(fresh.tab).not.toBe(first.tab)
    expect(fresh.session).toBe('idle')
  })

  describe.each([
    ['the list cannot be read', () => vi.spyOn(movesApi, 'list').mockRejectedValue(new Error('down'))],
    ['one move cannot be read', () => vi.spyOn(movesApi, 'get').mockRejectedValue(new Error('down'))],
    [
      'Resume has no move',
      () =>
        vi.spyOn(movesApi, 'list').mockResolvedValue({
          functions: [], moves: ['mp'].map(summary), links: { desktop: { pause: 'mp' }, mobile: {} }, idle: { desktop: false, mobile: false },
        }),
    ],
    [
      'Pause has no move',
      () =>
        vi.spyOn(movesApi, 'list').mockResolvedValue({
          functions: [], moves: ['mr'].map(summary), links: { desktop: { resume: 'mr' }, mobile: {} }, idle: { desktop: false, mobile: false },
        }),
    ],
  ])('without Pause and Resume (%s)', (_why, breakIt) => {
    it('ends the session, tells the owner and never runs the pinch gestures alone', async () => {
      breakIt()
      await start()
      expect(tracker.close).toHaveBeenCalled()
      expect(acks[acks.length - 1]).toMatchObject({ slug: 'b', id: 'c1', status: 'stopped' })
      expect(screen.getByText('Gestures stopped: set Pause and Resume in Settings → Moves')).toBeTruthy()
      rawBody = { ...poseWith(0.5), hands: [handAt(0.5, 0.5, true)] }
      await frame()
      await frame()
      expect(onActions).not.toHaveBeenCalled()
      expect(onMoves).not.toHaveBeenCalled()
    })
  })

  describe('closing what a hand was doing', () => {
    const pinchActions = () => onMoves.mock.calls.flatMap(([a]) => a).flatMap((a) => (a.type === 'pinch' ? a.actions : []))
    const holdPinch = async () => {
      await resume()
      rawBody = { ...poseWith(0.5), hands: [handAt(0.5, 0.5, false)] }
      for (let i = 0; i < 2; i++) await frame() // a hand already closed when it appears is not a pinch
      rawBody = { ...poseWith(0.5), hands: [handAt(0.5, 0.5, true)] }
      for (let i = 0; i < 4; i++) await frame()
      expect(pinchActions().some((a) => a.type === 'pinchStart')).toBe(true)
    }
    const kinds = () => onMoves.mock.calls.flatMap(([a]) => a.map((m) => m.type))

    it('a pause closes the open pinch and resets the recognizer, telling the canvas which pinches have moves', async () => {
      await start()
      await holdPinch()
      onMoves.mockClear()
      await frame({ moveId: 'mp', hand: null, at: null, fromT: null })
      expect(kinds()).toContain('pause')
      expect(pinchActions().some((a) => a.type === 'cancel')).toBe(true)
      const batch = onMoves.mock.calls.flatMap(([a]) => a).filter((a) => a.type === 'pinch')
      expect(batch.length).toBeGreaterThan(0)
      expect(batch.every((a) => a.type === 'pinch' && a.linked.length === 0)).toBe(true) // none of select/open/pan/start_drag/zoom is linked here
      expect(screen.getByText(/^Paused — do your Resume move/)).toBeTruthy()
    })

    it('stop_gestures applies the closing actions, then acks stopped', async () => {
      vi.spyOn(movesApi, 'list').mockResolvedValue({
        functions: [], moves: ['mp', 'mr', 'ms'].map(summary),
        links: { desktop: { ...LINKS, stop_gestures: 'ms' }, mobile: {} }, idle: { desktop: false, mobile: false },
      })
      await start()
      await holdPinch()
      onMoves.mockClear()
      await frame({ moveId: 'ms', hand: null, at: null, fromT: null })
      expect(pinchActions().some((a) => a.type === 'cancel')).toBe(true)
      expect(acks[acks.length - 1]).toMatchObject({ id: 'c1', status: 'stopped' })
      expect(tracker.close).toHaveBeenCalled()
    })

    it('the end of the session closes the open pinch', async () => {
      await start()
      await holdPinch()
      onMoves.mockClear()
      fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
      await flush()
      expect(pinchActions().some((a) => a.type === 'cancel')).toBe(true)
      expect(tracker.close).toHaveBeenCalled()
      // the canvas hears the pointer go and the session end, so its marks and focus go too
      const ends = onMoves.mock.calls.flatMap(([a]) => a).filter((a) => a.type !== 'pinch')
      expect(ends).toEqual([{ type: 'pointer', at: null, held: null }, { type: 'sessionEnd' }])
    })
  })

  it('a tracker that dies mid-session is acknowledged to the backend', async () => {
    await start()
    await resume()
    expect(acks.map((a) => a.status)).toContain('active')
    tracker.detect.mockImplementation(() => {
      throw new TrackingLost('gone')
    })
    await frame()
    expect(acks[acks.length - 1]).toMatchObject({ slug: 'b', id: 'c1', status: 'tracking_failed' })
  })
})
