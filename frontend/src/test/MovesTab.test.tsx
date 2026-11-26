import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BodyFrame } from '../moves/bodyTracker'

// Recording is the camera's business (moveCapture.test.tsx): here a recording gives what the test says.
let recorded: { frames: BodyFrame[] } | { error: string } | { cancelled: true }
const record = vi.fn(async () => recorded)
let phaseNow: 'idle' | 'starting' | 'recording' | number = 'idle'
vi.mock('../moves/capture', () => ({ useCapture: () => ({ phase: phaseNow, record, stop: vi.fn(), live: () => null, stats: { fps: phaseNow === 'idle' ? 0 : 28, delegate: phaseNow === 'idle' ? null : 'GPU', msPerFrame: 21, cameraFps: phaseNow === 'idle' ? 0 : 30 } }) }))

// Training is Task 3's: here it reports what the test says, and remembers what it was given.
let reports: unknown[] = []
const trained = vi.fn()
vi.mock('../moves/matcher', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../moves/matcher')>()
  return {
    ...actual,
    createMoveMatcher: (moves: unknown, idle: unknown) => {
      trained(moves, idle)
      return { report: () => reports, update: () => null, stillHeld: () => false, reset: () => undefined }
    },
  }
})

import { movesApi, type MoveList, type MoveSummary } from '../api/client'
import { MovesTab } from '../components/settings/MovesTab'
import { SettingsWindow } from '../components/settings/SettingsWindow'
import { useGestureSession } from '../store/gestureSession'

// The backend's exact shape (backend/app/moves.py list()): ids with their kind.
const FUNCTIONS: MoveList['functions'] = [
  { id: 'pause', kind: 'trigger' },
  { id: 'resume', kind: 'trigger' },
  { id: 'change_workflow', kind: 'trigger' },
  { id: 'focus', kind: 'trigger' },
  { id: 'zoom', kind: 'continuous' },
]
const mv = (id: string, name: string, n = 6): MoveSummary => ({ id, name, place: 'desktop', created_at: 1764000000.5, example_count: n })
let state: MoveList
let created: unknown[] = []
const user = userEvent.setup()

const frame = (t: number): BodyFrame => ({
  t,
  pose: new Float32Array(132).fill(0.5),
  world: new Float32Array(99).fill(0.1),
  hands: [{ id: 'h1', side: 'right', pts: new Float32Array(63).fill(0.4) }],
  aspect: 4 / 3,
})
const take = () => (recorded = { frames: [frame(1000), frame(1033), frame(1066)] })

beforeEach(() => {
  phaseNow = 'idle'
  recorded = { frames: [] }
  reports = []
  created = []
  record.mockClear()
  trained.mockClear()
  state = {
    functions: FUNCTIONS,
    moves: [mv('m1', 'Two-arm push'), mv('m2', 'Claw forward')],
    links: { desktop: { pause: 'm1', resume: 'm2', change_workflow: 'm1' }, mobile: {} },
    idle: { desktop: false, mobile: false },
  }
  useGestureSession.setState({ on: false, last: null })
  vi.spyOn(movesApi, 'list').mockImplementation(async () => structuredClone(state))
  vi.spyOn(movesApi, 'get').mockImplementation(async (id) => ({
    ...state.moves.find((m) => m.id === id)!,
    examples: [{ frames: [{ t: 0, pose: Array(132).fill(0.5), world: null, hands: [] }], aspect: 4 / 3 }],
  }))
  vi.spyOn(movesApi, 'idle').mockResolvedValue(null)
  vi.spyOn(movesApi, 'create').mockImplementation(async (name, place, examples) => {
    created.push({ name, place, examples })
    const m = mv('m9', name, examples.length)
    state.moves.push(m)
    return m
  })
  vi.spyOn(movesApi, 'remove').mockImplementation(async (id) => {
    state.moves = state.moves.filter((m) => m.id !== id)
    for (const p of ['desktop', 'mobile'] as const)
      for (const [f, v] of Object.entries(state.links[p])) if (v === id) delete state.links[p][f]
  })
  vi.spyOn(movesApi, 'link').mockImplementation(async (place, fn, id) => {
    if (id) state.links[place][fn] = id
    else delete state.links[place][fn]
  })
  vi.spyOn(movesApi, 'setIdle').mockImplementation(async (place, ex) => void (state.idle[place] = ex !== null))
  // jsdom has no canvas: the stick figure draws nothing
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
})
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

const desk = (fn: string) => within(row(fn)).getAllByRole('cell')[1]
const row = (fn: string) => document.querySelector(`[data-fn="${fn}"]`) as HTMLElement
const open = async (fn: string) => {
  render(<MovesTab />)
  await screen.findByText('Focus')
  await user.click(within(row(fn)).getAllByRole('button', { name: /^(Set|Change)$/ })[0])
  return screen.getByRole('dialog', { name: /Move for/ })
}
const recordFive = async (modal: HTMLElement) => {
  for (let i = 0; i < 5; i++) {
    take()
    await user.click(within(modal).getByRole('button', { name: /Record example/ }))
    await user.click(await within(modal).findByRole('button', { name: 'Keep' }))
    await waitFor(() => expect(within(modal).getByRole('status').textContent).toContain(`${i + 1} recorded`))
  }
}

describe('Settings Moves tab', () => {
  it('shows the live camera while counting down and recording, and the stick figure otherwise', async () => {
    phaseNow = 3
    const modal = await open('focus')
    expect(within(modal).getByRole('img', { name: 'Live camera with your tracked points' })).toBeTruthy()
    expect(within(modal).queryByRole('img', { name: 'Stick figure of the move' })).toBeNull()
    expect(within(modal).getByText('Camera 30 fps · GPU tracking 28 fps · 21 ms per frame')).toBeTruthy()
    cleanup()
    phaseNow = 'idle'
    const again = await open('focus')
    expect(within(again).queryByRole('img', { name: 'Live camera with your tracked points' })).toBeNull()
    expect(within(again).getByRole('img', { name: 'Stick figure of the move' })).toBeTruthy()
  })

  it('is a tab after Devices', async () => {
    render(<SettingsWindow onClose={() => undefined} initialTab="devices" />)
    const tabs = screen.getAllByRole('tab').map((t) => t.textContent)
    expect(tabs.indexOf('Moves')).toBe(tabs.indexOf('Devices') + 1)
  })

  it('search_filters_functions', async () => {
    render(<MovesTab />)
    await screen.findByText('Focus')
    expect(screen.getAllByTestId('function-row')).toHaveLength(5)
    await user.type(screen.getByRole('searchbox', { name: 'Search functions' }), 'zoom')
    expect(screen.getAllByTestId('function-row').map((r) => r.getAttribute('data-fn'))).toEqual(['zoom'])
    expect(screen.queryByText('Focus')).toBeNull()
  })

  it('shows the linked move, or not set, with Set or Change', async () => {
    render(<MovesTab />)
    await screen.findByText('Focus')
    expect(within(row('pause')).getByText('Two-arm push')).toBeTruthy()
    expect(within(row('pause')).getAllByRole('button', { name: 'Change' })).toHaveLength(1)
    expect(within(desk('focus')).getByText('not set')).toBeTruthy()
    expect(within(row('focus')).getAllByRole('button', { name: 'Set' })).toHaveLength(2) // desktop and the disabled mobile one
    expect((within(row('focus')).getAllByRole('button', { name: 'Show' })[0] as HTMLButtonElement).disabled).toBe(true)
  })

  it('set_opens_the_modal_for_that_function_and_place', async () => {
    const modal = await open('focus')
    expect(modal.getAttribute('aria-label')).toBe('Move for Focus')
    expect(within(modal).getByText(/Desktop move for/).textContent).toContain('Focus')
    expect(within(modal).getAllByTestId('stored-move')).toHaveLength(2)
    expect(within(modal).getAllByText(/6 examples · desktop webcam/)).toHaveLength(2)
    expect(within(modal).getByText(/also used by Pause, Change workflow/)).toBeTruthy()
  })

  it('recording_needs_five_examples_before_save', async () => {
    const modal = await open('focus')
    const save = within(modal).getByRole('button', { name: 'Save move' }) as HTMLButtonElement
    await user.type(within(modal).getByLabelText('Move name'), 'Wave')
    for (let i = 0; i < 4; i++) {
      take()
      await user.click(within(modal).getByRole('button', { name: /Record example/ }))
      await user.click(await within(modal).findByRole('button', { name: 'Keep' }))
      await waitFor(() => expect(within(modal).getByRole('status').textContent).toContain(`${i + 1} recorded`))
      expect(save.disabled).toBe(true)
    }
    expect(within(modal).getByRole('status').textContent).toContain('1 more needed')
    take()
    await user.click(within(modal).getByRole('button', { name: /Record example/ }))
    await user.click(await within(modal).findByRole('button', { name: 'Keep' }))
    await waitFor(() => expect(save.disabled).toBe(false))
    await user.click(save)
    await waitFor(() => expect(created).toHaveLength(1))
    expect(movesApi.create).toHaveBeenCalledWith('Wave', 'desktop', expect.any(Array))
    expect((created[0] as { examples: unknown[] }).examples).toHaveLength(5)
    await within(modal).findByText('Wave')
  })

  it('a new example plays back and waits for Keep or Discard, saying how often the hand was seen', async () => {
    const modal = await open('focus')
    take()
    await user.click(within(modal).getByRole('button', { name: /Record example/ }))
    expect(await within(modal).findByText('Your hand was seen in 3 of 3 frames')).toBeTruthy()
    expect(within(modal).getByText('Preview: Your new example')).toBeTruthy()
    expect((within(modal).getByRole('button', { name: /Record example/ }) as HTMLButtonElement).disabled).toBe(true)
    expect(within(modal).queryByRole('button', { name: 'Remove last' })).toBeNull()
    await user.click(within(modal).getByRole('button', { name: 'Discard' }))
    expect(within(modal).queryByText(/recorded/)).toBeNull()
    expect(within(modal).queryByRole('button', { name: 'Keep' })).toBeNull()
    // a take where the tracker never found the hand says so
    recorded = { frames: [frame(1000), frame(1033), frame(1066)].map((f) => ({ ...f, hands: [] })) }
    await user.click(within(modal).getByRole('button', { name: /Record example/ }))
    const warn = await within(modal).findByText(/Your hand was seen in 0 of 3 frames/)
    expect(warn.className).toContain('settings-warn')
    await user.click(within(modal).getByRole('button', { name: 'Keep' }))
    await waitFor(() => expect(within(modal).getByRole('status').textContent).toContain('1 recorded'))
  })

  it('a_recording_that_failed_says_why_and_counts_nothing', async () => {
    const modal = await open('focus')
    recorded = { error: 'Camera blocked: allow it for this site and try again' }
    await user.click(within(modal).getByRole('button', { name: /Record example/ }))
    expect((await within(modal).findByRole('alert')).textContent).toContain('Camera blocked')
    expect(within(modal).queryByText(/recorded/)).toBeNull()
  })

  it('change_workflow_asks_for_pushes_both_ways', async () => {
    const modal = await open('change_workflow')
    expect(modal.textContent).toContain('Record pushes both ways, at least 3 each.')
    cleanup()
    const other = await open('focus')
    expect(other.textContent).not.toContain('pushes both ways')
  })

  it('a_recording_sends_numbers_only', async () => {
    const modal = await open('focus')
    await user.type(within(modal).getByLabelText('Move name'), 'Wave')
    await recordFive(modal)
    await user.click(within(modal).getByRole('button', { name: 'Save move' }))
    await waitFor(() => expect(created).toHaveLength(1))
    const body = created[0] as { name: string; place: string; examples: { frames: { t: number; pose: number[]; hands: { side: string; pts: number[] }[] }[]; aspect: number }[] }
    const bad: string[] = []
    const walk = (v: unknown, at: string) => {
      if (typeof v === 'number' || v === null) return
      if (typeof v === 'string') return void (v.startsWith('data:') && bad.push(at))
      if (Array.isArray(v)) return v.forEach((x, i) => walk(x, `${at}[${i}]`))
      if (v !== null && typeof v === 'object' && Object.getPrototypeOf(v) === Object.prototype)
        return void Object.entries(v).forEach(([k, x]) => walk(x, `${at}.${k}`))
      bad.push(at) // a Float32Array, a Blob, a canvas ...
    }
    walk(body, 'body')
    expect(bad).toEqual([])
    expect(JSON.parse(JSON.stringify(body)).examples[0].frames[0].pose).toHaveLength(132)
    // the example starts at 0 and keeps its aspect
    expect(body.examples[0].frames.map((f) => f.t)).toEqual([0, 33, 66])
    expect(body.examples[0].aspect).toBeCloseTo(4 / 3)
    expect(Object.keys(body.examples[0].frames[0].hands[0]).sort()).toEqual(['pts', 'side'])
  })

  it('use_selected_links_the_move', async () => {
    const modal = await open('focus')
    const use = within(modal).getByRole('button', { name: 'Use selected' }) as HTMLButtonElement
    expect(use.disabled).toBe(true)
    await user.click(within(modal).getByRole('radio', { name: 'Pick Claw forward' }))
    await user.click(use)
    await waitFor(() => expect(movesApi.link).toHaveBeenCalledWith('desktop', 'focus', 'm2'))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: /Move for/ })).toBeNull())
    expect(within(row('focus')).getByText('Claw forward')).toBeTruthy()
  })

  it('delete_clears_every_link_to_the_move', async () => {
    const modal = await open('focus')
    const item = within(modal).getAllByTestId('stored-move')[0]
    await user.click(within(item).getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(movesApi.remove).toHaveBeenCalledWith('m1'))
    await waitFor(() => expect(within(modal).getAllByTestId('stored-move')).toHaveLength(1))
    expect(within(desk('pause')).getByText('not set')).toBeTruthy()
    expect(within(desk('change_workflow')).getByText('not set')).toBeTruthy()
    // (a running session is stopped by the backend, with the reason: see CanvasGestures.test)
    expect(screen.getByText('Gestures need a Pause and a Resume move before they can start.')).toBeTruthy()
  })

  it('unlinking_a_function_sends_a_null_link', async () => {
    const modal = await open('resume')
    await user.click(within(modal).getByRole('button', { name: 'Unlink' }))
    await waitFor(() => expect(movesApi.link).toHaveBeenCalledWith('desktop', 'resume', null))
    await waitFor(() => expect(screen.getByText('Gestures need a Pause and a Resume move before they can start.')).toBeTruthy())
  })

  it('focuses_the_modal_so_Escape_closes_only_the_modal', async () => {
    const onClose = vi.fn()
    render(<SettingsWindow onClose={onClose} initialTab="moves" />)
    await screen.findByText('Focus')
    await user.click(within(row('focus')).getAllByRole('button', { name: 'Set' })[0])
    const modal = screen.getByRole('dialog', { name: /Move for/ })
    expect(document.activeElement).toBe(modal)
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('dialog', { name: /Move for/ })).toBeNull()
    expect(onClose).not.toHaveBeenCalled()
  })

  it('without_Pause_and_Resume_a_banner_says_so', async () => {
    state.links.desktop = { pause: 'm1' }
    render(<MovesTab />)
    expect((await screen.findByRole('alert')).textContent).toBe('Gestures need a Pause and a Resume move before they can start.')
  })

  it('the_mobile_column_is_disabled', async () => {
    render(<MovesTab />)
    await screen.findByText('Focus')
    const cell = within(row('pause')).getAllByRole('cell')[2]
    for (const b of within(cell).getAllByRole('button')) expect((b as HTMLButtonElement).disabled).toBe(true)
    expect(within(cell).getByText('needs the mobile app')).toBeTruthy()
    expect(within(cell).getByText('not set')).toBeTruthy()
  })

  it('recording_is_disabled_while_gestures_are_on', async () => {
    useGestureSession.setState({ on: true })
    const modal = await open('focus')
    expect((within(modal).getByRole('button', { name: /Record example/ }) as HTMLButtonElement).disabled).toBe(true)
    expect(within(modal).getByText('Stop gestures to record')).toBeTruthy()
    expect((screen.getByRole('button', { name: 'Record ordinary movement' }) as HTMLButtonElement).disabled).toBe(true)
    act(() => useGestureSession.setState({ on: false }))
    expect((within(modal).getByRole('button', { name: /Record example/ }) as HTMLButtonElement).disabled).toBe(false)
  })
})

describe('ordinary movement', () => {
  it('says it is strongly recommended until recorded, then stores 30 s as the idle example', async () => {
    render(<MovesTab />)
    await screen.findByText('Focus')
    expect(screen.getByText(/Strongly recommended/)).toBeTruthy()
    take()
    await user.click(screen.getByRole('button', { name: 'Record ordinary movement' }))
    expect(record).toHaveBeenCalledWith({ countdown: 3, ms: 30000, max: 900 })
    await waitFor(() => expect(movesApi.setIdle).toHaveBeenCalledWith('desktop', expect.objectContaining({ frames: expect.any(Array) })))
    await waitFor(() => expect(screen.queryByText(/Strongly recommended/)).toBeNull())
    await user.click(screen.getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(movesApi.setIdle).toHaveBeenLastCalledWith('desktop', null))
  })

  it('retrains after an ordinary movement change', async () => {
    render(<MovesTab />)
    await screen.findByText('Focus')
    await waitFor(() => expect(trained).toHaveBeenCalledTimes(1))
    take()
    await user.click(screen.getByRole('button', { name: 'Record ordinary movement' }))
    await waitFor(() => expect(trained).toHaveBeenCalledTimes(2))
  })
})

describe('the training report', () => {
  const rep = (o: Record<string, unknown>) => ({ moveId: 'm1', usable: 5, threshold: 1, looWorst: 1, idleNearest: null, conflictsWithIdle: false, outlierExamples: [], reverseOf: [], ...o })

  it('says "Checking your moves…" first, then each move in plain words', async () => {
    reports = [rep({ moveId: 'm1', usable: 1 }), rep({ moveId: 'm2', outlierExamples: [1, 3], conflictsWithIdle: true })]
    render(<MovesTab />)
    expect(await screen.findByText('Checking your moves…')).toBeTruthy()
    await screen.findAllByText("Can't fire yet: re-record it")
    expect(screen.queryByText('Checking your moves…')).toBeNull()
    expect(screen.getByText("Example 2 didn't fit and isn't used")).toBeTruthy()
    expect(screen.getByText("Example 4 didn't fit and isn't used")).toBeTruthy()
    expect(screen.getByText('Looks like your ordinary movement, so it may rarely fire')).toBeTruthy()
    const [moves, idle] = trained.mock.calls[0]
    expect((moves as { id: string }[]).map((m) => m.id)).toEqual(['m1', 'm2'])
    expect(idle).toBeNull()
  })

  it('says so when the check fails, instead of silently showing nothing', async () => {
    vi.spyOn(movesApi, 'get').mockRejectedValue(new Error('down'))
    render(<MovesTab />)
    expect(await screen.findByText("Couldn't check your moves")).toBeTruthy()
    expect(screen.queryByText('Checking your moves…')).toBeNull()
  })

  it('trains after a save, but not after a link', async () => {
    const modal = await open('focus')
    await waitFor(() => expect(trained).toHaveBeenCalledTimes(1))
    await user.click(within(modal).getByRole('radio', { name: 'Pick Claw forward' }))
    await user.click(within(modal).getByRole('button', { name: 'Use selected' }))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: /Move for/ })).toBeNull())
    expect(trained).toHaveBeenCalledTimes(1)
    await user.click(within(row('zoom')).getAllByRole('button', { name: 'Set' })[0])
    const m2 = screen.getByRole('dialog', { name: /Move for/ })
    await user.type(within(m2).getByLabelText('Move name'), 'Wave')
    await recordFive(m2)
    await user.click(within(m2).getByRole('button', { name: 'Save move' }))
    await waitFor(() => expect(trained).toHaveBeenCalledTimes(2))
    expect((trained.mock.calls[1][0] as { id: string }[]).map((m) => m.id)).toEqual(['m1', 'm2', 'm9'])
  })
})

describe('This browser', () => {
  const stubGl = (renderer: string | null, unmasked = true) => {
    const gl = {
      RENDERER: 0x1f01,
      getExtension: (n: string) => (unmasked && n === 'WEBGL_debug_renderer_info' ? { UNMASKED_RENDERER_WEBGL: 0x9246 } : null),
      getParameter: (p: number) => (p === 0x9246 ? `${renderer} (unmasked)` : renderer),
    }
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(((kind: string) => (kind === 'webgl' && renderer ? gl : null)) as never)
  }
  const gpu = (v: unknown) => Object.defineProperty(navigator, 'gpu', { value: v, configurable: true })
  afterEach(() => Reflect.deleteProperty(navigator, 'gpu'))
  const line = async () => (await screen.findByTestId('this-browser')).textContent

  it('reads the unmasked WebGL renderer and the WebGPU adapter, and says there is no session yet', async () => {
    stubGl('ANGLE RX 7800')
    gpu({ requestAdapter: async () => ({ info: { vendor: 'amd', architecture: 'rdna-3' } }) })
    render(<MovesTab />)
    expect(await line()).toBe('This browser: WebGL ANGLE RX 7800 (unmasked) · WebGPU available (amd rdna-3) · last session: no session yet')
  })

  it('falls back to RENDERER without the debug extension, and shows the last session', async () => {
    stubGl('Mesa Renderer', false)
    gpu({ requestAdapter: async () => ({ info: {} }) })
    useGestureSession.setState({ last: { delegate: 'GPU', fps: 28, msPerFrame: 12, cameraFps: 30 } })
    render(<MovesTab />)
    expect(await line()).toBe('This browser: WebGL Mesa Renderer · WebGPU available · last session: GPU · 28 fps · 12 ms per frame')
  })

  it('says so with no WebGPU, no WebGL, an adapter that is null or one that throws', async () => {
    stubGl(null)
    render(<MovesTab />)
    expect(await line()).toContain('WebGL not available · WebGPU not available ·')
    cleanup()
    gpu({ requestAdapter: async () => null })
    render(<MovesTab />)
    expect(await line()).toContain('WebGPU not available (no adapter)')
    cleanup()
    gpu({ requestAdapter: async () => { throw new Error('boom') } })
    render(<MovesTab />)
    expect(await line()).toContain('WebGPU not available (adapter request failed)')
  })

  it('sends nothing about the browser to the backend', async () => {
    stubGl('ANGLE RX 7800')
    gpu({ requestAdapter: async () => ({ info: { vendor: 'amd', architecture: 'rdna-3' } }) })
    const fetchMock = vi.fn(async () => new Response('{}'))
    vi.stubGlobal('fetch', fetchMock)
    render(<MovesTab />)
    await line()
    expect(JSON.stringify(fetchMock.mock.calls)).not.toMatch(/ANGLE|rdna/)
  })
})

