import { describe, expect, it } from 'vitest'
import type { BodyFrame, Side } from '../moves/bodyTracker'
import { createMoveController, DRAG_LOST_MS, MATCH_SPAN_MS, type MoveAction, type MoveControllerDeps, PUSH_MIN_SHOULDERS } from '../moves/controller'
import { POINT_HOLD_MS } from '../moves/pointer'
import { FUNCTION_INFO } from '../moves/functions'
import type { MoveMatch } from '../moves/matcher'
import type { GestureAction } from '../gestures/recognizer'

type P = [number, number]

function hand(side: Side, at: P): BodyFrame['hands'][number] {
  const pts = new Float32Array(63)
  for (const i of [4, 8]) {
    pts[i * 3] = at[0]
    pts[i * 3 + 1] = at[1]
  }
  // index extended: the wrist (0) below, the PIP (6) between it and the tip (8)
  pts[0] = at[0]
  pts[1] = at[1] + 0.2
  pts[6 * 3] = at[0]
  pts[6 * 3 + 1] = at[1] + 0.1
  return { id: side, side, pts }
}

function frame(t: number, o: { wrists?: [P, P]; left?: P; right?: P; shoulders?: [P, P] | null } = {}): BodyFrame {
  const pose = new Float32Array(132)
  const sh = o.shoulders === undefined ? ([[0.4, 0.3], [0.6, 0.3]] as [P, P]) : o.shoulders
  if (sh) {
    pose[11 * 4] = sh[0][0]
    pose[11 * 4 + 1] = sh[0][1]
    pose[12 * 4] = sh[1][0]
    pose[12 * 4 + 1] = sh[1][1]
    pose[11 * 4 + 3] = 1
    pose[12 * 4 + 3] = 1
  }
  const [l, r] = o.wrists ?? [[0.4, 0.5], [0.6, 0.5]]
  pose[15 * 4] = l[0]
  pose[15 * 4 + 1] = l[1]
  pose[16 * 4] = r[0]
  pose[16 * 4 + 1] = r[1]
  pose[15 * 4 + 3] = 1
  pose[16 * 4 + 3] = 1
  const hands = []
  if (o.left) hands.push(hand('left', o.left))
  if (o.right) hands.push(hand('right', o.right))
  return { t, pose, world: null, hands, aspect: 1 }
}

const match = (moveId: string, extra: Partial<MoveMatch> = {}): MoveMatch => ({ moveId, hand: null, at: { x: 0.3, y: 0.4 }, fromT: null, ...extra })
const types = (a: MoveAction[]) => a.map((x) => x.type)
const noPointer = (a: MoveAction[]) => a.filter((x) => x.type !== 'pointer')

/** The controller with the every-frame pointer action left out, for the tests about the rest. */
function ctl(links: Record<string, string>, deps?: MoveControllerDeps) {
  const c = createMoveController(links, deps)
  return { ...c, update: (...args: Parameters<typeof c.update>) => noPointer(c.update(...args)) }
}

/** Holds the right index tip still at `at` from t0 until it is held; returns the time after. */
function hold(c: { update: (f: BodyFrame, m: MoveMatch | null, p: GestureAction[]) => MoveAction[] }, t0: number, at: P): number {
  let t = t0
  for (; t <= t0 + POINT_HOLD_MS + 33; t += 33) c.update(frame(t, { right: at }), null, [])
  return t
}

const LINKS = {
  pause: 'mp',
  resume: 'mr',
  change_workflow: 'mw',
  focus: 'mf',
  start_drag: 'mturn',
  stop_drag: 'mstop',
  zoom: 'mzoom',
  pan: 'mpan',
  centre_on_focus: 'mc',
  stop_gestures: 'mx',
}

function running(held: (id: string) => boolean = () => false, links: Record<string, string> = LINKS) {
  const c = ctl(links, { stillHeld: (id) => held(id) })
  c.update(frame(0), match('mr'), [])
  expect(c.paused()).toBe(false)
  return c
}

describe('move controller', () => {
  it('starts_paused_and_only_resume_acts', () => {
    const c = ctl({ ...LINKS, select: 'ms' }, { stillHeld: () => false })
    expect(c.paused()).toBe(true)
    const tap: GestureAction = { type: 'tap', hand: 'a', x: 1, y: 2 }
    const cursor: GestureAction = { type: 'cursor', hand: 'a', x: 1, y: 2, pinched: false }
    expect(c.update(frame(0), match('mf'), [tap])).toEqual([])
    expect(c.update(frame(10), match('ms'), [tap])).toEqual([])
    expect(c.update(frame(20), match('mx'), [])).toEqual([])
    expect(c.update(frame(30), null, [cursor, tap])).toEqual([{ type: 'pinch', actions: [cursor], linked: ['select', 'pan', 'start_drag', 'zoom'] }])
    expect(c.update(frame(40), match('mr'), [])).toEqual([{ type: 'resume' }])
    expect(c.paused()).toBe(false)
    const t = hold(c, 50, [0.5, 0.5])
    expect(types(c.update(frame(t, { right: [0.5, 0.5] }), match('mf'), []))).toEqual(['focus'])
  })

  it('sends the pointer every frame, paused too, with no held point while paused', () => {
    const c = createMoveController(LINKS, { stillHeld: () => false })
    // paused: the tip shows, but a steady tip never holds
    let out: MoveAction[] = []
    for (let t = 0; t <= POINT_HOLD_MS + 100; t += 33) {
      out = c.update(frame(t, { right: [0.4, 0.3] }), null, [])
      expect(out[0]).toMatchObject({ type: 'pointer', held: null })
    }
    expect(out[0]).toMatchObject({ type: 'pointer', at: { x: expect.closeTo(0.4), y: expect.closeTo(0.3) }, held: null })
    // no hand: still sent, with nothing
    expect(c.update(frame(1000), null, [])).toEqual([{ type: 'pointer', at: null, held: null }])
    // running: the pointer comes first, before the other actions
    c.update(frame(1100), match('mr'), [])
    const run = c.update(frame(1200), match('mc'), [])
    expect(types(run)).toEqual(['pointer', 'centreToggle'])
    let t = 1233
    for (; t <= 1233 + POINT_HOLD_MS + 33; t += 33) out = c.update(frame(t, { right: [0.4, 0.3] }), null, [])
    expect(out[0]).toMatchObject({ type: 'pointer', held: { x: expect.closeTo(0.4), y: expect.closeTo(0.3) } })
  })

  it('focus aims at the held point and is offered only while one is held', () => {
    const c = running()
    expect(c.allowed().has('mf')).toBe(false)
    expect(c.update(frame(10, { right: [0.6, 0.7] }), match('mf', { hand: 'right' }), [])).toEqual([])
    const t = hold(c, 20, [0.6, 0.7])
    expect(c.allowed().has('mf')).toBe(true)
    // the match's own point and the hand's thumb do not matter: the held tip does
    const out = c.update(frame(t, { right: [0.6, 0.7] }), match('mf', { hand: 'right', at: { x: 0.1, y: 0.9 } }), [])
    expect(out).toEqual([{ type: 'focus', at: { x: expect.closeTo(0.6), y: expect.closeTo(0.7) } }])
  })

  it('start_drag grabs whatever the canvas says is focused, wherever the hand is', () => {
    const c = running()
    c.canvasSaid({ focus: 'node' })
    expect(c.allowed().has('mturn')).toBe(true)
    expect(c.update(frame(100, { right: [0.9, 0.9] }), match('mturn', { hand: 'right' }), [])).toEqual([{ type: 'dragStart', hand: 'right' }])
    const d = running()
    d.canvasSaid({ focus: 'node' })
    d.canvasSaid({ focus: null })
    expect(d.allowed().has('mturn')).toBe(false)
    expect(d.update(frame(100, { right: [0.9, 0.9] }), match('mturn', { hand: 'right' }), [])).toEqual([])
  })

  it('the focus outlives a drag, a pause and a resume', () => {
    const c = running()
    c.canvasSaid({ focus: 'port' })
    c.update(frame(100, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])
    c.update(frame(200, { right: [0.5, 0.5] }), match('mstop'), [])
    expect(c.allowed().has('mturn')).toBe(true)
    c.update(frame(300), match('mp'), [])
    c.update(frame(400), match('mr'), [])
    expect(c.allowed().has('mturn')).toBe(true)
    expect(types(c.update(frame(500, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), []))).toEqual(['dragStart'])
    // reset forgets it
    c.reset()
    c.update(frame(600), match('mr'), [])
    expect(c.allowed().has('mturn')).toBe(false)
  })

  it('open and remove act on a focused box only', () => {
    const c = running(() => false, { ...LINKS, open: 'mo', remove: 'mrm' })
    expect(c.allowed().has('mo')).toBe(false)
    expect(c.allowed().has('mrm')).toBe(false)
    c.canvasSaid({ focus: 'port' })
    expect(c.allowed().has('mo')).toBe(false)
    expect(c.allowed().has('mrm')).toBe(false)
    expect(c.update(frame(50), match('mo'), [])).toEqual([])
    expect(c.update(frame(60), match('mrm'), [])).toEqual([])
    c.canvasSaid({ focus: 'node' })
    expect(c.allowed().has('mo')).toBe(true)
    expect(c.allowed().has('mrm')).toBe(true)
    expect(c.update(frame(100), match('mo'), [])).toEqual([{ type: 'open' }])
    expect(c.update(frame(200), match('mrm'), [])).toEqual([{ type: 'remove' }])
  })

  it('a_move_linked_to_pause_and_resume_toggles', () => {
    const c = ctl({ pause: 'm', resume: 'm' })
    expect(c.update(frame(0), match('m'), [])).toEqual([{ type: 'resume' }])
    expect(c.update(frame(2000), match('m'), [])).toEqual([{ type: 'pause' }])
    expect(c.update(frame(4000), match('m'), [])).toEqual([{ type: 'resume' }])
  })

  it('push_left_or_down_is_next_right_or_up_is_previous', () => {
    const cases: [string, [P, P], [P, P], 1 | -1][] = [
      ['left', [[0.6, 0.5], [0.8, 0.5]], [[0.3, 0.5], [0.5, 0.5]], 1],
      ['right', [[0.3, 0.5], [0.5, 0.5]], [[0.6, 0.5], [0.8, 0.5]], -1],
      ['down', [[0.4, 0.3], [0.6, 0.3]], [[0.42, 0.6], [0.62, 0.6]], 1],
      ['up', [[0.4, 0.6], [0.6, 0.6]], [[0.38, 0.3], [0.58, 0.3]], -1],
    ]
    for (const [name, from, to, step] of cases) {
      const c = running()
      c.update(frame(10_000, { wrists: from }), null, [])
      c.update(frame(10_500, { wrists: [[(from[0][0] + to[0][0]) / 2, (from[0][1] + to[0][1]) / 2], to[1]] }), null, [])
      const out = c.update(frame(10_000 + MATCH_SPAN_MS, { wrists: to }), match('mw'), [])
      expect(out, name).toEqual([{ type: 'workflow', step }])
    }
  })

  it('a_push_under_a_quarter_of_the_shoulder_width_changes_nothing', () => {
    expect(PUSH_MIN_SHOULDERS).toBe(0.25)
    // shoulders 0.2 apart: a push needs 0.05
    const push = (d: number, shoulders?: [P, P] | null) => {
      const c = running()
      c.update(frame(10_000, { wrists: [[0.4, 0.5], [0.6, 0.5]], shoulders }), null, [])
      return c.update(frame(10_000 + MATCH_SPAN_MS, { wrists: [[0.4 - d, 0.5], [0.6 - d, 0.5]], shoulders }), match('mw'), [])
    }
    expect(push(0.04)).toEqual([])
    expect(push(0.06)).toEqual([{ type: 'workflow', step: 1 }])
    // wider shoulders (nearer the camera) need a longer push
    expect(push(0.06, [[0.3, 0.3], [0.7, 0.3]])).toEqual([])
    expect(push(0.11, [[0.3, 0.3], [0.7, 0.3]])).toEqual([{ type: 'workflow', step: 1 }])
    // no shoulders seen: no way to tell a push from a twitch
    expect(push(0.3, null)).toEqual([])
  })

  it('the_canvas_outcome_disarms_a_missed_focus_and_ends_a_drag_it_is_not_carrying', () => {
    const c = running()
    c.canvasSaid({ focus: 'node' })
    c.canvasSaid({ focus: null }) // the focus found nothing
    expect(c.update(frame(200, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])).toEqual([])
    c.canvasSaid({ focus: 'node' })
    // an outcome that does not mention the focus leaves it
    c.canvasSaid({})
    expect(types(c.update(frame(400, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), []))).toEqual(['dragStart'])
    c.canvasSaid({ dragEnded: true }) // refused, or the mouse took over
    const t = hold(c, 500, [0.5, 0.5])
    expect(types(c.update(frame(t, { right: [0.5, 0.5] }), match('mf'), []))).toEqual(['focus'])
    expect(c.update(frame(t + 100), match('mstop'), [])).toEqual([]) // nothing to drop
  })

  it('motion_older_than_the_span_does_not_count', () => {
    const c = running()
    c.update(frame(1000, { wrists: [[0.9, 0.5], [0.9, 0.5]] }), null, [])
    c.update(frame(3000, { wrists: [[0.3, 0.5], [0.3, 0.5]] }), null, [])
    c.update(frame(3500, { wrists: [[0.35, 0.5], [0.35, 0.5]] }), null, [])
    // Within the last second the wrists moved right (0.3 -> 0.5), whatever came before.
    expect(c.update(frame(4000, { wrists: [[0.5, 0.5], [0.5, 0.5]] }), match('mw'), [])).toEqual([{ type: 'workflow', step: -1 }])
  })

  it('only the moves that can act now are allowed to match', () => {
    const c = ctl({ ...LINKS, select: 'ms' }, { stillHeld: () => false })
    const sorted = () => [...c.allowed()].sort()
    // paused: resume does not compete with anything
    expect(sorted()).toEqual(['mr'])
    c.update(frame(0), match('mr'), [])
    // running, nothing held or focused: no focus, no start or stop of a drag, no resume
    expect(sorted()).toEqual(['mc', 'mp', 'ms', 'mw', 'mx', 'mzoom', 'mpan'].sort())
    c.canvasSaid({ focus: 'node' })
    expect(sorted()).toContain('mturn')
    c.update(frame(200, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])
    // dragging: only the release
    expect(sorted()).toEqual(['mstop'])
    c.update(frame(300, { right: [0.5, 0.5] }), match('mstop'), [])
    expect(sorted()).not.toContain('mstop')
    expect(sorted()).toContain('mturn') // the focus outlives the drag
  })

  it('a move linked to several functions is allowed when any of them can act', () => {
    const c = ctl({ pause: 'm', resume: 'm' }, { stillHeld: () => false })
    expect([...c.allowed()]).toEqual(['m'])
    c.update(frame(0), match('m'), [])
    expect(c.paused()).toBe(false)
    expect([...c.allowed()]).toEqual(['m'])
  })

  it('with nothing focused, the claw does nothing', () => {
    const { focus: _, ...noFocus } = LINKS
    const c = running(() => false, noFocus)
    expect([...c.allowed()]).not.toContain('mturn')
    expect(c.update(frame(100, { right: [0.5, 0.5] }), match('mturn', { hand: 'right', fromT: 50 }), [])).toEqual([])
  })

  it('the release drops the box where the index tip was when the release turn began', () => {
    const c = running()
    c.canvasSaid({ focus: 'node' })
    // the thumb tip stays away from the index tip all along: only the index tip counts
    const f = (t: number, at: P) => {
      const fr = frame(t, { right: at })
      fr.hands[0].pts[4 * 3] = at[0] - 0.1
      fr.hands[0].pts[4 * 3 + 1] = at[1] + 0.15
      return fr
    }
    c.update(f(200, [0.5, 0.5]), match('mturn', { hand: 'right' }), [])
    c.update(f(233, [0.55, 0.52]), null, [])
    c.update(f(266, [0.6, 0.55]), null, []) // the release turn begins here
    c.update(f(300, [0.65, 0.58]), null, [])
    const out = c.update(f(333, [0.7, 0.6]), match('mstop', { hand: 'right', fromT: 280 }), [])
    expect(out).toEqual([
      { type: 'dragMove', at: { x: expect.closeTo(0.7), y: expect.closeTo(0.6) } },
      { type: 'dragMove', at: { x: expect.closeTo(0.6), y: expect.closeTo(0.55) } },
      { type: 'dragEnd', commit: true },
    ])
  })

  it('a release made by the other hand, or with no start time, adds no extra move', () => {
    const c = running()
    c.canvasSaid({ focus: 'node' })
    c.update(frame(200, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])
    c.update(frame(233, { right: [0.6, 0.5] }), null, [])
    expect(c.update(frame(266, { right: [0.7, 0.5] }), match('mstop', { hand: 'left', fromT: 233 }), [])).toEqual([
      { type: 'dragMove', at: { x: expect.closeTo(0.7), y: expect.closeTo(0.5) } },
      { type: 'dragEnd', commit: true },
    ])
    c.update(frame(300, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])
    expect(c.update(frame(333, { right: [0.7, 0.5] }), match('mstop', { hand: 'right', fromT: null }), [])).toEqual([
      { type: 'dragMove', at: { x: expect.closeTo(0.7), y: expect.closeTo(0.5) } },
      { type: 'dragEnd', commit: true },
    ])
  })

  it('undo acts while running, and is not offered while paused or dragging', () => {
    const c = ctl({ ...LINKS, undo: 'mu' }, { stillHeld: () => false })
    expect(c.allowed().has('mu')).toBe(false)
    c.update(frame(0), match('mr'), [])
    expect(c.allowed().has('mu')).toBe(true)
    expect(c.update(frame(100), match('mu'), [])).toEqual([{ type: 'undo' }])
    c.canvasSaid({ focus: 'node' })
    c.update(frame(300, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])
    expect(c.allowed().has('mu')).toBe(false)
  })

  it('start_drag_needs_a_focus_and_stop_drag_needs_a_drag', () => {
    const c = running()
    expect(c.update(frame(100, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])).toEqual([])
    expect(c.update(frame(200), match('mstop'), [])).toEqual([])
    // a focus move alone arms nothing: the canvas's outcome does
    const t = hold(c, 250, [0.5, 0.5])
    expect(types(c.update(frame(t, { right: [0.5, 0.5] }), match('mf'), []))).toEqual(['focus'])
    expect(c.update(frame(t + 10, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])).toEqual([])
    c.canvasSaid({ focus: 'node' })
    expect(c.update(frame(t + 20, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])).toEqual([{ type: 'dragStart', hand: 'right' }])
    expect(c.update(frame(t + 30), match('mstop'), [])).toEqual([{ type: 'dragEnd', commit: true }])
    expect(c.update(frame(t + 40), match('mstop'), [])).toEqual([])
  })

  it('the_node_follows_the_turning_hand', () => {
    const c = running()
    c.canvasSaid({ focus: 'node' })
    c.update(frame(200, { left: [0.1, 0.1], right: [0.7, 0.6] }), match('mturn', { hand: 'left' }), [])
    expect(c.update(frame(300, { left: [0.2, 0.3], right: [0.9, 0.9] }), null, [])).toEqual([{ type: 'dragMove', at: { x: expect.closeTo(0.2), y: expect.closeTo(0.3) } }])
    // A focus while dragging is ignored.
    expect(c.update(frame(400, { left: [0.25, 0.3] }), match('mf'), [])).toEqual([{ type: 'dragMove', at: { x: expect.closeTo(0.25), y: expect.closeTo(0.3) } }])
  })

  it('the carried box follows the index fingertip, not the thumb-index midpoint', () => {
    const c = running()
    c.canvasSaid({ focus: 'node' })
    c.update(frame(200, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])
    const f = frame(300, { right: [0.6, 0.4] })
    const pts = f.hands[0].pts
    pts[4 * 3] = 0.2 // the thumb tip away from the index tip
    pts[4 * 3 + 1] = 0.8
    expect(c.update(f, null, [])).toEqual([{ type: 'dragMove', at: { x: expect.closeTo(0.6), y: expect.closeTo(0.4) } }])
  })

  it('zoom_follows_the_hands_that_made_it', () => {
    let held = true
    const c = running(() => held)
    const start = c.update(frame(100, { left: [0.2, 0.5], right: [0.4, 0.5] }), match('mzoom'), [])
    expect(start).toEqual([{ type: 'zoomStart', separation: expect.closeTo(0.2), mid: { x: expect.closeTo(0.3), y: 0.5 } }])
    const move = c.update(frame(200, { left: [0.1, 0.5], right: [0.5, 0.5] }), null, [])
    expect(move).toEqual([{ type: 'zoomUpdate', separation: expect.closeTo(0.4), mid: { x: expect.closeTo(0.3), y: 0.5 } }])
    held = false
    expect(c.update(frame(300, { left: [0.0, 0.5], right: [0.6, 0.5] }), null, [])).toEqual([{ type: 'zoomEnd' }])
    expect(c.update(frame(400, { left: [0.0, 0.5], right: [0.7, 0.5] }), null, [])).toEqual([])
  })

  it('pan_follows_the_hand_while_held_then_stops', () => {
    let held = true
    const c = running(() => held)
    expect(c.update(frame(100, { right: [0.5, 0.5] }), match('mpan', { hand: 'right' }), [])).toEqual([])
    const out = c.update(frame(200, { right: [0.6, 0.45] }), null, [])
    expect(out).toEqual([{ type: 'pan', dx: expect.closeTo(0.1), dy: expect.closeTo(-0.05) }])
    held = false
    expect(c.update(frame(300, { right: [0.7, 0.45] }), null, [])).toEqual([])
  })

  it('no_zoom_or_workflow_change_while_dragging', () => {
    const c = running()
    c.canvasSaid({ focus: 'node' })
    c.update(frame(200, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])
    const out1 = c.update(frame(300, { left: [0.2, 0.5], right: [0.5, 0.5] }), match('mzoom'), [])
    expect(types(out1)).toEqual(['dragMove'])
    const out2 = c.update(frame(400, { right: [0.5, 0.5], wrists: [[0.9, 0.5], [0.9, 0.5]] }), match('mw'), [])
    expect(types(out2)).toEqual(['dragMove'])
  })

  it('a_pinch_passes_only_for_unlinked_functions', () => {
    const tap: GestureAction = { type: 'tap', hand: 'a', x: 1, y: 2 }
    const drop: GestureAction = { type: 'drop', hand: 'a', x: 1, y: 2, dx: 3, dy: 4 }
    const zoom: GestureAction = { type: 'zoomStart', x: 1, y: 2, separation: 3 }
    const cur: GestureAction = { type: 'cursor', hand: 'a', x: 1, y: 2, pinched: true }
    const all = [cur, tap, drop, zoom]
    const pinchOf = (links: Record<string, string>) => running(() => false, { resume: 'mr', ...links }).update(frame(10), null, all)

    expect(pinchOf({})).toEqual([{ type: 'pinch', actions: all, linked: [] }])
    // zoom linked: no pinch zoom. pan linked: node drag by pinch still passes (the canvas drops the pan half).
    expect(pinchOf({ zoom: 'z', pan: 'p' })).toEqual([{ type: 'pinch', actions: [cur, tap, drop], linked: ['pan', 'zoom'] }])
    // start_drag linked: pinch pan still passes.
    expect(pinchOf({ start_drag: 's' })).toEqual([{ type: 'pinch', actions: all, linked: ['start_drag'] }])
    // both drag halves linked: no pinch drag.
    expect(pinchOf({ pan: 'p', start_drag: 's' })).toEqual([{ type: 'pinch', actions: [cur, tap, zoom], linked: ['pan', 'start_drag'] }])
    // select linked: a tap no longer passes (it would select), the others do.
    expect(pinchOf({ select: 's' })).toEqual([{ type: 'pinch', actions: [cur, drop, zoom], linked: ['select'] }])
  })

  it('losing_the_body_mid_drag_ends_the_drag_reverted', () => {
    const c = running()
    c.canvasSaid({ focus: 'node' })
    c.update(frame(200, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])
    expect(types(c.update(frame(300, { right: [0.5, 0.5] }), null, []))).toEqual(['dragMove'])
    expect(c.update(frame(400), null, [])).toEqual([])
    expect(c.update(frame(300 + DRAG_LOST_MS), null, [])).toEqual([])
    expect(c.update(frame(300 + DRAG_LOST_MS + 1), null, [])).toEqual([{ type: 'dragEnd', commit: false }])
    expect(c.update(frame(300 + DRAG_LOST_MS + 50), null, [])).toEqual([])
  })

  it('a_pause_ends_a_drag_and_a_zoom_reverted', () => {
    const c = running(() => true)
    c.canvasSaid({ focus: 'node' })
    c.update(frame(200, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])
    expect(c.update(frame(300, { right: [0.5, 0.5] }), match('mp'), [])).toEqual([
      { type: 'dragEnd', commit: false },
      { type: 'pause' },
    ])
    const z = running(() => true)
    z.update(frame(100, { left: [0.2, 0.5], right: [0.4, 0.5] }), match('mzoom'), [])
    expect(types(z.update(frame(200), match('mp'), []))).toEqual(['zoomEnd', 'pause'])
  })

  it('the_simple_triggers_and_reset', () => {
    const c = running()
    expect(c.update(frame(10), match('mc'), [])).toEqual([{ type: 'centreToggle' }])
    expect(c.update(frame(20), match('mx'), [])).toEqual([{ type: 'stopGestures' }])
    c.canvasSaid({ focus: 'node' })
    c.update(frame(40, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])
    // the pointer goes first (no tip, nothing held), then the ends, then the canvas drops its focus
    expect(c.reset()).toEqual([{ type: 'pointer', at: null, held: null }, { type: 'dragEnd', commit: false }, { type: 'sessionEnd' }])
    expect(c.paused()).toBe(true)
    expect(createMoveController(LINKS).reset()).toEqual([{ type: 'pointer', at: null, held: null }, { type: 'sessionEnd' }])
  })

  it('every_backend_function_has_copy', () => {
    expect(Object.keys(FUNCTION_INFO)).toEqual([
      'pause', 'resume', 'change_workflow', 'focus', 'start_drag', 'stop_drag', 'zoom',
      'centre_on_focus', 'select', 'open', 'remove', 'undo', 'pan', 'stop_gestures',
    ])
    expect(FUNCTION_INFO.change_workflow.label).toBe('Change workflow')
    expect(FUNCTION_INFO.change_workflow.description).toBe('Push left or down for the next workflow, right or up for the previous one')
    expect(FUNCTION_INFO.remove).toEqual({ label: 'Remove', description: 'Remove the focused box from the canvas; Undo brings it back', kind: 'trigger' })
    expect(FUNCTION_INFO.focus.description).toBe('Focus the box or connection your pointing finger holds on')
    expect(FUNCTION_INFO.start_drag.description).toBe('Grab the focused box, or pull a wire from the focused connection, wherever your hand is')
    expect(FUNCTION_INFO.stop_drag.description).toBe('Drop what you are carrying; a wire connects to the connection that lights up')
    expect(FUNCTION_INFO.open.description).toBe('Open the focused box')
  })

  it('a_pause_match_stops_the_other_functions_on_the_move', () => {
    const c = running(() => true, { resume: 'mr', pause: 'mx', zoom: 'mx' })
    expect(c.update(frame(100, { left: [0.2, 0.5], right: [0.4, 0.5] }), match('mx'), [])).toEqual([{ type: 'pause' }])
    expect(c.paused()).toBe(true)
    const z = running(() => true, { resume: 'mr', pause: 'mx', zoom: 'mz', focus: 'mx' })
    z.update(frame(100, { left: [0.2, 0.5], right: [0.4, 0.5] }), match('mz'), [])
    expect(types(z.update(frame(200, { left: [0.2, 0.5], right: [0.4, 0.5] }), match('mx'), []))).toEqual(['zoomEnd', 'pause'])
  })


  it('only_one_of_drag_zoom_and_pan_runs_at_a_time', () => {
    // A match during a zoom starts neither a drag nor a pan.
    const z = running(() => true)
    z.canvasSaid({ focus: 'node' })
    z.update(frame(200, { left: [0.2, 0.5], right: [0.4, 0.5] }), match('mzoom'), [])
    expect(types(z.update(frame(300, { left: [0.2, 0.5], right: [0.4, 0.5] }), match('mturn', { hand: 'right' }), []))).toEqual(['zoomUpdate'])
    expect(types(z.update(frame(400, { left: [0.2, 0.5], right: [0.4, 0.5] }), match('mpan', { hand: 'right' }), []))).toEqual(['zoomUpdate'])
    // A pan during a drag does nothing, and neither does a zoom or a drag during a pan.
    const d = running(() => true)
    d.canvasSaid({ focus: 'node' })
    d.update(frame(200, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])
    expect(types(d.update(frame(300, { right: [0.5, 0.5] }), match('mpan', { hand: 'right' }), []))).toEqual(['dragMove'])
    expect(types(d.update(frame(400, { right: [0.6, 0.5] }), null, []))).toEqual(['dragMove'])
    const p = running(() => true)
    p.canvasSaid({ focus: 'node' })
    p.update(frame(200, { right: [0.5, 0.5] }), match('mpan', { hand: 'right' }), [])
    expect(types(p.update(frame(300, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), []))).toEqual(['pan'])
    expect(types(p.update(frame(400, { left: [0.2, 0.5], right: [0.5, 0.5] }), match('mzoom'), []))).toEqual(['pan'])
  })

  it('a_pause_during_a_pinch_drag_or_zoom_closes_it', () => {
    const c = running(undefined, { resume: 'mr', pause: 'mp', stop_gestures: 'mx' })
    c.update(frame(100), null, [
      { type: 'pinchStart', hand: 'a', x: 1, y: 1 },
      { type: 'dragStart', hand: 'a', x: 2, y: 2, originX: 1, originY: 1 },
    ])
    expect(c.update(frame(200), match('mp'), [])).toEqual([
      { type: 'pinch', actions: [{ type: 'cancel', hand: 'a', reason: 'reset', dragging: true }], linked: [] },
      { type: 'pause' },
    ])
    // A closed pinch is not closed twice.
    c.update(frame(300), match('mr'), [])
    expect(c.update(frame(400), match('mp'), [])).toEqual([{ type: 'pause' }])

    const z = running(undefined, { resume: 'mr', pause: 'mp', stop_gestures: 'mx' })
    z.update(frame(100), null, [{ type: 'zoomStart', x: 1, y: 2, separation: 3 }, { type: 'zoomUpdate', x: 1, y: 2, separation: 4, scale: 1.3 }])
    const out = z.update(frame(200), match('mx'), [])
    expect(out[0]).toEqual({ type: 'pinch', actions: [{ type: 'zoomEnd', x: 1, y: 2, separation: 4, scale: 1 }], linked: [] })
    expect(out[1]).toEqual({ type: 'stopGestures' })
  })

  it('a_match_with_no_hand_skips_actions_that_need_one', () => {
    const c = running()
    c.canvasSaid({ focus: 'node' })
    expect(c.update(frame(200, { right: [0.5, 0.5] }), match('mturn'), [])).toEqual([])
    expect(c.update(frame(300, { right: [0.5, 0.5] }), match('mpan'), [])).toEqual([])
  })
})
