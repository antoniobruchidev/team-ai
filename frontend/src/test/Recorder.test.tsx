import { act, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError, api } from '../api/client'
import Recorder from '../components/phone/Recorder'

const track = vi.hoisted(() => ({
  stop: vi.fn(),
  listeners: {} as Record<string, () => void>,
  addEventListener(ev: string, fn: () => void) {
    this.listeners[ev] = fn
  },
}))

class FakeRecorder {
  static instances: FakeRecorder[] = []
  static isTypeSupported = vi.fn((t: string) => t === 'audio/webm;codecs=opus')
  mimeType: string
  state = 'inactive'
  ondataavailable: ((e: { data: Blob }) => void) | null = null
  onstop: (() => void) | null = null
  onerror: (() => void) | null = null
  constructor(_s: unknown, opts?: { mimeType?: string }) {
    this.mimeType = opts?.mimeType ?? ''
    FakeRecorder.instances.push(this)
  }
  startArgs: unknown[] = []
  start(...args: unknown[]) {
    this.startArgs = args
    this.state = 'recording'
  }
  stop() {
    this.state = 'inactive'
    this.ondataavailable?.({ data: new Blob(['abc'], { type: 'audio/webm' }) })
    this.onstop?.()
  }
}

const getUserMedia = vi.fn()

beforeEach(() => {
  FakeRecorder.instances = []
  track.stop.mockClear()
  track.listeners = {}
  getUserMedia.mockReset()
  getUserMedia.mockResolvedValue({ getTracks: () => [track] })
  vi.stubGlobal('MediaRecorder', FakeRecorder)
  Object.defineProperty(navigator, 'mediaDevices', { value: { getUserMedia }, configurable: true })
  vi.stubGlobal('isSecureContext', true)
  URL.createObjectURL = vi.fn(() => 'blob:clip')
  URL.revokeObjectURL = vi.fn()
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

async function record() {
  await userEvent.click(screen.getByRole('button', { name: 'Record' }))
  await screen.findByText(/Tap to stop/)
}

describe('Recorder', () => {
  it('test_tap_records_and_shows_timer', async () => {
    render(<Recorder slug="wf" running />)
    expect(screen.getByText('Tap to talk · keyboard off')).toBeTruthy()
    await record()
    expect(screen.getByText(/● 0:00/)).toBeTruthy()
    expect(screen.getByText('Tap to stop · stops by itself at 5:00')).toBeTruthy()
    expect(FakeRecorder.instances[0].mimeType).toBe('audio/webm;codecs=opus')
  })

  it('test_stop_goes_to_review_nothing_uploaded', async () => {
    const send = vi.spyOn(api, 'sendVoice')
    render(<Recorder slug="wf" running />)
    await record()
    await userEvent.click(screen.getByRole('button', { name: 'Stop' }))
    expect(await screen.findByText(/recorded · nothing uploaded yet/)).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Discard' })).toBeTruthy()
    expect(screen.getByRole('button', { name: '▶ Play' })).toBeTruthy()
    expect(send).not.toHaveBeenCalled()
    expect(track.stop).toHaveBeenCalled()
  })

  it('test_send_shows_heard_text', async () => {
    const send = vi.spyOn(api, 'sendVoice').mockResolvedValue({ text: 'hello there' })
    render(<Recorder slug="wf" running />)
    await record()
    await userEvent.click(screen.getByRole('button', { name: 'Stop' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Send' }))
    expect(await screen.findByText('sent: "hello there"')).toBeTruthy()
    expect(send).toHaveBeenCalledTimes(1)
    expect(send.mock.calls[0][0]).toBe('wf')
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:clip')
    expect(screen.getByRole('button', { name: 'Record' })).toBeTruthy()
  })

  it('shows nothing heard for an empty transcript', async () => {
    vi.spyOn(api, 'sendVoice').mockResolvedValue({ text: '' })
    render(<Recorder slug="wf" running />)
    await record()
    await userEvent.click(screen.getByRole('button', { name: 'Stop' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Send' }))
    expect(await screen.findByText('nothing heard')).toBeTruthy()
  })

  it('test_send_failure_keeps_clip', async () => {
    vi.spyOn(api, 'sendVoice').mockRejectedValue(new Error('a clip is already being transcribed'))
    render(<Recorder slug="wf" running />)
    await record()
    await userEvent.click(screen.getByRole('button', { name: 'Stop' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Send' }))
    expect(await screen.findByText('a clip is already being transcribed')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Send' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Discard' })).toBeTruthy()
  })

  it('test_discard_returns_idle', async () => {
    render(<Recorder slug="wf" running />)
    await record()
    await userEvent.click(screen.getByRole('button', { name: 'Stop' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Discard' }))
    expect(screen.getByText('Tap to talk · keyboard off')).toBeTruthy()
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:clip')
  })

  it('test_insecure_context_disables', () => {
    vi.stubGlobal('isSecureContext', false)
    render(<Recorder slug="wf" running />)
    expect((screen.getByRole('button', { name: 'Record' }) as HTMLButtonElement).disabled).toBe(true)
    expect(screen.getByText('HTTPS is needed for the microphone')).toBeTruthy()
  })

  it('stays enabled for gesture commands when the operator is not running', () => {
    render(<Recorder slug="wf" running={false} />)
    expect((screen.getByRole('button', { name: 'Record' }) as HTMLButtonElement).disabled).toBe(false)
    expect(
      screen.getByText('The operator is not running: only \u201cstart gestures\u201d and \u201cstop gestures\u201d work now.'),
    ).toBeTruthy()
  })

  it('sends a gesture clip while the operator is not running', async () => {
    vi.spyOn(api, 'sendVoice').mockResolvedValue({ text: 'start gestures', gesture: { action: 'start', status: 'active' } })
    render(<Recorder slug="wf" running={false} />)
    await record()
    await userEvent.click(screen.getByRole('button', { name: 'Stop' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Send' }))
    expect(await screen.findByText("Gestures on: the computer's camera is tracking")).toBeTruthy()
  })

  it('shows the refusal for dictation while the operator is not running, keeping the clip', async () => {
    vi.spyOn(api, 'sendVoice').mockRejectedValue(new ApiError(409, 'the operator is not running'))
    render(<Recorder slug="wf" running={false} />)
    await record()
    await userEvent.click(screen.getByRole('button', { name: 'Stop' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Send' }))
    expect(await screen.findByText('the operator is not running')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Send' })).toBeTruthy()
  })

  it('shows a message and returns to idle when the microphone is refused', async () => {
    getUserMedia.mockRejectedValue(new Error('Permission denied'))
    render(<Recorder slug="wf" running />)
    await userEvent.click(screen.getByRole('button', { name: 'Record' }))
    expect(await screen.findByText(/Microphone unavailable: Permission denied/)).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Record' })).toBeTruthy()
  })

  it('runs before() once per Send, ahead of sendVoice', async () => {
    const order: string[] = []
    const before = vi.fn(async () => {
      order.push('before')
    })
    vi.spyOn(api, 'sendVoice').mockImplementation(async () => {
      order.push('send')
      return { text: 'x' }
    })
    render(<Recorder slug="wf" running before={before} />)
    await record()
    expect(before).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: 'Stop' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Send' }))
    await screen.findByText('sent: "x"')
    expect(order).toEqual(['before', 'send'])
  })

  it('keeps the clip and skips sendVoice when before() rejects', async () => {
    const send = vi.spyOn(api, 'sendVoice')
    render(<Recorder slug="wf" running before={async () => Promise.reject(new Error('Esc failed'))} />)
    await record()
    await userEvent.click(screen.getByRole('button', { name: 'Stop' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Send' }))
    expect(await screen.findByText('Esc failed')).toBeTruthy()
    expect(screen.queryByText(/Microphone unavailable/)).toBeNull()
    expect(send).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: 'Send' })).toBeTruthy()
  })

  it('stops the stream when unmounted while getUserMedia is pending', async () => {
    let resolve!: (s: unknown) => void
    getUserMedia.mockReturnValue(new Promise((r) => (resolve = r)))
    const { unmount } = render(<Recorder slug="wf" running />)
    await userEvent.click(screen.getByRole('button', { name: 'Record' }))
    unmount()
    await act(async () => {
      resolve({ getTracks: () => [track] })
    })
    expect(track.stop).toHaveBeenCalled()
    expect(FakeRecorder.instances).toHaveLength(0)
  })

  it('lets the browser choose when isTypeSupported is missing', async () => {
    vi.stubGlobal('MediaRecorder', class extends FakeRecorder {})
    ;(MediaRecorder as unknown as Record<string, unknown>).isTypeSupported = undefined
    render(<Recorder slug="wf" running />)
    await record()
    expect(FakeRecorder.instances[0].mimeType).toBe('')
  })

  it('goes to review with the data when the recorder errors', async () => {
    render(<Recorder slug="wf" running />)
    await record()
    const r = FakeRecorder.instances[0]
    r.ondataavailable?.({ data: new Blob(['abc'], { type: 'audio/webm' }) })
    act(() => r.onerror?.())
    expect(await screen.findByText(/recorded · nothing uploaded yet/)).toBeTruthy()
    expect(screen.getByText(/Recording stopped/)).toBeTruthy()
    expect(track.stop).toHaveBeenCalled()
  })

  it('goes to idle with a message when the microphone ends without data', async () => {
    render(<Recorder slug="wf" running />)
    await record()
    act(() => track.listeners.ended?.())
    expect(await screen.findByText(/Recording stopped/)).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Record' })).toBeTruthy()
    expect(track.stop).toHaveBeenCalled()
  })

  it('releases the microphone when unmounted mid-recording', async () => {
    const { unmount } = render(<Recorder slug="wf" running />)
    await record()
    unmount()
    expect(track.stop).toHaveBeenCalled()
  })

  it('test_auto_stop_at_five_minutes', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false })
    render(<Recorder slug="wf" running />)
    await act(async () => {
      screen.getByRole('button', { name: 'Record' }).click()
    })
    expect(screen.getByText(/Tap to stop/)).toBeTruthy()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(299_000)
    })
    expect(screen.getByText(/Tap to stop/)).toBeTruthy()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_500)
    })
    expect(screen.getByText(/5:00 recorded · nothing uploaded yet/)).toBeTruthy()
  })
})

describe('timeslice', () => {
  it('starts the recorder with a 1 s timeslice so an ended recording keeps its audio', async () => {
    render(<Recorder slug="wf" running />)
    await record()
    expect(FakeRecorder.instances[0]!.startArgs).toEqual([1000])
  })
})

describe('onBusy', () => {
  it('reports busy from recording until the clip is discarded', async () => {
    const onBusy = vi.fn()
    render(<Recorder slug="w" running onBusy={onBusy} />)
    expect(onBusy).toHaveBeenLastCalledWith(false)
    await record()
    expect(onBusy).toHaveBeenLastCalledWith(true)
    await userEvent.click(screen.getByRole('button', { name: 'Stop' }))
    await screen.findByRole('button', { name: 'Discard' })
    expect(onBusy).toHaveBeenLastCalledWith(true)
    await userEvent.click(screen.getByRole('button', { name: 'Discard' }))
    expect(onBusy).toHaveBeenLastCalledWith(false)
  })
})

describe('gesture commands', () => {
  async function say(reply: Awaited<ReturnType<typeof api.sendVoice>>) {
    vi.spyOn(api, 'sendVoice').mockResolvedValue(reply)
    const onDone = vi.fn()
    render(<Recorder slug="wf" running onDone={onDone} />)
    await record()
    await userEvent.click(screen.getByRole('button', { name: 'Stop' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Send' }))
    await screen.findByRole('button', { name: 'Record' })
    return onDone
  }

  it('shows that gestures are on when the desktop camera started', async () => {
    const onDone = await say({ text: 'Start gestures.', gesture: { action: 'start', status: 'active' } })
    expect(screen.getByText("Gestures on: the computer's camera is tracking")).toBeTruthy()
    expect(screen.queryByText(/sent: /)).toBeNull()
    expect(onDone).toHaveBeenCalledWith("Gestures on: the computer's camera is tracking")
  })

  it('shows that gestures are off when the desktop camera stopped', async () => {
    await say({ text: 'stop gestures', gesture: { action: 'stop', status: 'stopped' } })
    expect(screen.getByText("Gestures off: the computer's camera is released")).toBeTruthy()
  })

  it('asks for the camera on the computer when the desktop needs permission', async () => {
    await say({ text: 'start gestures', gesture: { action: 'start', status: 'permission_required' } })
    expect(
      screen.getByText("Allow the camera on the computer, in the browser's prompt or with Enable camera"),
    ).toBeTruthy()
  })

  it('says hand tracking could not load on the computer, apart from the camera', async () => {
    await say({ text: 'start gestures', gesture: { action: 'start', status: 'tracking_failed' } })
    expect(screen.getByText('Hand tracking could not load on the computer')).toBeTruthy()
    expect(screen.queryByText(/camera is unavailable/)).toBeNull()
  })

  it('says hand tracking is still loading when it was too slow', async () => {
    await say({ text: 'start gestures', gesture: { action: 'start', status: 'tracking_slow' } })
    expect(screen.getByText('Hand tracking is still loading on the computer: say it again in a moment')).toBeTruthy()
  })

  it('says the desktop camera is unavailable', async () => {
    await say({ text: 'start gestures', gesture: { action: 'start', status: 'unavailable' } })
    expect(screen.getByText("The computer's camera is unavailable: check it and say it again")).toBeTruthy()
  })

  it('says a start that was stopped before it began', async () => {
    await say({ text: 'start gestures', gesture: { action: 'start', status: 'stopped' } })
    expect(screen.getByText('Gestures were stopped before they started.')).toBeTruthy()
    expect(screen.queryByText(/unavailable/)).toBeNull()
  })

  it('shows the refusal text when no single desktop tab has the workflow open', async () => {
    const detail = 'No desktop tab has this workflow open: open it on the computer and say it again.'
    vi.spyOn(api, 'sendVoice').mockRejectedValue(new ApiError(409, detail))
    render(<Recorder slug="wf" running />)
    await record()
    await userEvent.click(screen.getByRole('button', { name: 'Stop' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Send' }))
    expect(await screen.findByText(detail)).toBeTruthy()
  })

  it('keeps the ordinary copy for dictation', async () => {
    await say({ text: 'start the gestures workflow' })
    expect(screen.getByText('sent: "start the gestures workflow"')).toBeTruthy()
  })
})
