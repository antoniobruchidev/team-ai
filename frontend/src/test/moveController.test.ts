import { describe, expect, it } from 'vitest'
import type { BodyFrame, Side } from '../moves/bodyTracker'
import { createMoveController, DRAG_LOST_MS, MATCH_SPAN_MS, type MoveAction, PUSH_MIN_SHOULDERS } from '../moves/controller'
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

const match = (moveId: string, extra: Partial<MoveMatch> = {}): MoveMatch => ({ moveId, hand: null, at: { x: 0.3, y: 0.4 }, from: null, ...extra })
const types = (a: MoveAction[]) => a.map((x) => x.type)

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
  const c = createMoveController(links, { stillHeld: (id) => held(id) })
  c.update(frame(0), match('mr'), [])
  expect(c.paused()).toBe(false)
  return c
}

describe('move controller', () => {
  it('starts_paused_and_only_resume_acts', () => {
    const c = createMoveController({ ...LINKS, select: 'ms' }, { stillHeld: () => false })
    expect(c.paused()).toBe(true)
    const tap: GestureAction = { type: 'tap', hand: 'a', x: 1, y: 2 }
    const cursor: GestureAction = { type: 'cursor', hand: 'a', x: 1, y: 2, pinched: false }
    expect(c.update(frame(0), match('mf'), [tap])).toEqual([])
    expect(c.update(frame(10), match('ms'), [tap])).toEqual([])
    expect(c.update(frame(20), match('mx'), [])).toEqual([])
    expect(c.update(frame(30), null, [cursor, tap])).toEqual([{ type: 'pinch', actions: [cursor], linked: ['select', 'pan', 'start_drag', 'zoom'] }])
    expect(c.update(frame(40), match('mr'), [])).toEqual([{ type: 'resume' }])
    expect(c.paused()).toBe(false)
    expect(types(c.update(frame(50), match('mf'), []))).toEqual(['focus'])
  })

  it('a focus aims where the cursor is (between thumb and index), not at the wrist', () => {
    const c = running()
    const acts = c.update(frame(500, { right: [0.6, 0.7] }), match('mf', { hand: 'right', at: { x: 0.1, y: 0.9 } }), [])
    expect(acts.find((a) => a.type === 'focus')).toMatchObject({ at: { x: expect.closeTo(0.6), y: expect.closeTo(0.7) } })
    // without that hand in the frame, the match's own point
    const d = running()
    expect(d.update(frame(500), match('mf', { hand: 'right' }), []).find((a) => a.type === 'focus')).toMatchObject({ at: { x: 0.3, y: 0.4 } })
  })

  it('a_move_linked_to_pause_and_resume_toggles', () => {
    const c = createMoveController({ pause: 'm', resume: 'm' })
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
    c.update(frame(100), match('mf'), [])
    c.canvasSaid({ focusMissed: true })
    expect(c.update(frame(200, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])).toEqual([])
    c.update(frame(300), match('mf'), [])
    expect(types(c.update(frame(400, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), []))).toEqual(['dragStart'])
    c.canvasSaid({ dragEnded: true }) // refused, or the mouse took over
    expect(types(c.update(frame(500, { right: [0.5, 0.5] }), match('mf'), []))).toEqual(['focus'])
    expect(c.update(frame(600), match('mstop'), [])).toEqual([]) // nothing to drop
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
    const c = createMoveController({ ...LINKS, select: 'ms' }, { stillHeld: () => false })
    const sorted = () => [...c.allowed()].sort()
    // paused: resume does not compete with anything
    expect(sorted()).toEqual(['mr'])
    c.update(frame(0), match('mr'), [])
    // running, no focus: no start or stop of a drag, no resume
    expect(sorted()).toEqual(['mc', 'mf', 'mp', 'ms', 'mw', 'mx', 'mzoom', 'mpan'].sort())
    c.update(frame(100), match('mf'), [])
    expect(sorted()).toContain('mturn')
    c.update(frame(200, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])
    // dragging: only the release
    expect(sorted()).toEqual(['mstop'])
    c.update(frame(300, { right: [0.5, 0.5] }), match('mstop'), [])
    expect(sorted()).not.toContain('mstop')
    expect(sorted()).not.toContain('mturn')
  })

  it('a move linked to several functions is allowed when any of them can act', () => {
    const c = createMoveController({ pause: 'm', resume: 'm' }, { stillHeld: () => false })
    expect([...c.allowed()]).toEqual(['m'])
    c.update(frame(0), match('m'), [])
    expect(c.paused()).toBe(false)
    expect([...c.allowed()]).toEqual(['m'])
  })

  it('with no focus move, a drag picks up the box under the hand cursor', () => {
    const { focus: _, ...noFocus } = LINKS
    const c = running(() => false, noFocus)
    expect([...c.allowed()]).toContain('mturn')
    // the cursor drifts while the claw turns: the grab aims where it was when the turn began
    const out = c.update(frame(100, { right: [0.5, 0.5] }), match('mturn', { hand: 'right', from: { x: 0.2, y: 0.3 } }), [])
    expect(out).toEqual([{ type: 'focus', at: { x: 0.2, y: 0.3 } }, { type: 'dragStart', hand: 'right' }])
    expect([...c.allowed()]).toEqual(['mstop'])
    // nothing under the cursor: the canvas refuses the carry, and the drag is over
    c.canvasSaid({ focusMissed: true, dragEnded: true })
    expect([...c.allowed()]).toContain('mturn')
  })

  it('the release drops the box where the cursor was when the release turn began', () => {
    const c = running()
    c.update(frame(100), match('mf'), [])
    c.update(frame(200, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])
    const out = c.update(frame(300, { right: [0.7, 0.6] }), match('mstop', { hand: 'right', from: { x: 0.6, y: 0.55 } }), [])
    expect(out).toEqual([
      { type: 'dragMove', at: { x: expect.closeTo(0.7), y: expect.closeTo(0.6) } },
      { type: 'dragMove', at: { x: 0.6, y: 0.55 } },
      { type: 'dragEnd', commit: true },
    ])
  })

  it('undo acts while running, and is not offered while paused or dragging', () => {
    const c = createMoveController({ ...LINKS, undo: 'mu' }, { stillHeld: () => false })
    expect(c.allowed().has('mu')).toBe(false)
    c.update(frame(0), match('mr'), [])
    expect(c.allowed().has('mu')).toBe(true)
    expect(c.update(frame(100), match('mu'), [])).toEqual([{ type: 'undo' }])
    c.update(frame(200), match('mf'), [])
    c.update(frame(300, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])
    expect(c.allowed().has('mu')).toBe(false)
  })

  it('start_drag_needs_a_focus_and_stop_drag_needs_a_drag', () => {
    const c = running()
    expect(c.update(frame(100, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])).toEqual([])
    expect(c.update(frame(200), match('mstop'), [])).toEqual([])
    expect(types(c.update(frame(300), match('mf'), []))).toEqual(['focus'])
    expect(c.update(frame(400, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])).toEqual([{ type: 'dragStart', hand: 'right' }])
    // The drag used the focus: a second start needs a new focus.
    expect(c.update(frame(500), match('mstop'), [])).toEqual([{ type: 'dragEnd', commit: true }])
    expect(c.update(frame(600, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])).toEqual([])
  })

  it('the_node_follows_the_turning_hand', () => {
    const c = running()
    c.update(frame(100), match('mf'), [])
    c.update(frame(200, { left: [0.1, 0.1], right: [0.7, 0.6] }), match('mturn', { hand: 'left' }), [])
    expect(c.update(frame(300, { left: [0.2, 0.3], right: [0.9, 0.9] }), null, [])).toEqual([{ type: 'dragMove', at: { x: expect.closeTo(0.2), y: expect.closeTo(0.3) } }])
    // A focus while dragging is ignored.
    expect(c.update(frame(400, { left: [0.25, 0.3] }), match('mf'), [])).toEqual([{ type: 'dragMove', at: { x: expect.closeTo(0.25), y: expect.closeTo(0.3) } }])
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
    c.update(frame(100), match('mf'), [])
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
    c.update(frame(100), match('mf'), [])
    c.update(frame(200, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])
    expect(types(c.update(frame(300, { right: [0.5, 0.5] }), null, []))).toEqual(['dragMove'])
    expect(c.update(frame(400), null, [])).toEqual([])
    expect(c.update(frame(300 + DRAG_LOST_MS), null, [])).toEqual([])
    expect(c.update(frame(300 + DRAG_LOST_MS + 1), null, [])).toEqual([{ type: 'dragEnd', commit: false }])
    expect(c.update(frame(300 + DRAG_LOST_MS + 50), null, [])).toEqual([])
  })

  it('a_pause_ends_a_drag_and_a_zoom_reverted', () => {
    const c = running(() => true)
    c.update(frame(100), match('mf'), [])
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
    c.update(frame(30), match('mf'), [])
    c.update(frame(40, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])
    expect(c.reset()).toEqual([{ type: 'dragEnd', commit: false }])
    expect(c.paused()).toBe(true)
  })

  it('every_backend_function_has_copy', () => {
    expect(Object.keys(FUNCTION_INFO)).toEqual([
      'pause', 'resume', 'change_workflow', 'focus', 'start_drag', 'stop_drag', 'zoom',
      'centre_on_focus', 'select', 'open', 'undo', 'pan', 'stop_gestures',
    ])
    expect(FUNCTION_INFO.change_workflow.label).toBe('Change workflow')
    expect(FUNCTION_INFO.change_workflow.description).toBe('Push left or down for the next workflow, right or up for the previous one')
  })

  it('a_pause_match_stops_the_other_functions_on_the_move', () => {
    const c = running(() => true, { resume: 'mr', pause: 'mx', zoom: 'mx' })
    expect(c.update(frame(100, { left: [0.2, 0.5], right: [0.4, 0.5] }), match('mx'), [])).toEqual([{ type: 'pause' }])
    expect(c.paused()).toBe(true)
    const z = running(() => true, { resume: 'mr', pause: 'mx', zoom: 'mz', focus: 'mx' })
    z.update(frame(100, { left: [0.2, 0.5], right: [0.4, 0.5] }), match('mz'), [])
    expect(types(z.update(frame(200, { left: [0.2, 0.5], right: [0.4, 0.5] }), match('mx'), []))).toEqual(['zoomEnd', 'pause'])
  })

  it('a_pause_clears_the_focus', () => {
    const c = running(undefined, { resume: 'mr', pause: 'mp', focus: 'mf', start_drag: 'mturn' })
    c.update(frame(100), match('mf'), [])
    c.update(frame(200), match('mp'), [])
    c.update(frame(300), match('mr'), [])
    expect(c.update(frame(400, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])).toEqual([])
  })

  it('only_one_of_drag_zoom_and_pan_runs_at_a_time', () => {
    // A match during a zoom starts neither a drag nor a pan.
    const z = running(() => true)
    z.update(frame(100), match('mf'), [])
    z.update(frame(200, { left: [0.2, 0.5], right: [0.4, 0.5] }), match('mzoom'), [])
    expect(types(z.update(frame(300, { left: [0.2, 0.5], right: [0.4, 0.5] }), match('mturn', { hand: 'right' }), []))).toEqual(['zoomUpdate'])
    expect(types(z.update(frame(400, { left: [0.2, 0.5], right: [0.4, 0.5] }), match('mpan', { hand: 'right' }), []))).toEqual(['zoomUpdate'])
    // A pan during a drag does nothing, and neither does a zoom or a drag during a pan.
    const d = running(() => true)
    d.update(frame(100), match('mf'), [])
    d.update(frame(200, { right: [0.5, 0.5] }), match('mturn', { hand: 'right' }), [])
    expect(types(d.update(frame(300, { right: [0.5, 0.5] }), match('mpan', { hand: 'right' }), []))).toEqual(['dragMove'])
    expect(types(d.update(frame(400, { right: [0.6, 0.5] }), null, []))).toEqual(['dragMove'])
    const p = running(() => true)
    p.update(frame(100), match('mf'), [])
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
    c.update(frame(100), match('mf'), [])
    expect(c.update(frame(200, { right: [0.5, 0.5] }), match('mturn'), [])).toEqual([])
    expect(c.update(frame(300, { right: [0.5, 0.5] }), match('mpan'), [])).toEqual([])
  })
})
