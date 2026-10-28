import { act, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api/client'
import Recorder from '../components/phone/Recorder'

const track = vi.hoisted(() => ({ stop: vi.fn() }))

class FakeRecorder {
  static instances: FakeRecorder[] = []
  static isTypeSupported = vi.fn((t: string) => t === 'audio/webm;codecs=opus')
  mimeType: string
  state = 'inactive'
  ondataavailable: ((e: { data: Blob }) => void) | null = null
  onstop: (() => void) | null = null
  constructor(_s: unknown, opts?: { mimeType?: string }) {
    this.mimeType = opts?.mimeType ?? ''
    FakeRecorder.instances.push(this)
  }
  start() {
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
    expect(screen.getByText('Tap to talk')).toBeTruthy()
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
    expect(screen.getByText('Tap to talk')).toBeTruthy()
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:clip')
  })

  it('test_insecure_context_disables', () => {
    vi.stubGlobal('isSecureContext', false)
    render(<Recorder slug="wf" running />)
    expect((screen.getByRole('button', { name: 'Record' }) as HTMLButtonElement).disabled).toBe(true)
    expect(screen.getByText('HTTPS is needed for the microphone')).toBeTruthy()
  })

  it('disables when the operator is not running', () => {
    render(<Recorder slug="wf" running={false} />)
    expect((screen.getByRole('button', { name: 'Record' }) as HTMLButtonElement).disabled).toBe(true)
    expect(screen.getByText('the operator is not running')).toBeTruthy()
  })

  it('shows a message and returns to idle when the microphone is refused', async () => {
    getUserMedia.mockRejectedValue(new Error('Permission denied'))
    render(<Recorder slug="wf" running />)
    await userEvent.click(screen.getByRole('button', { name: 'Record' }))
    expect(await screen.findByText(/Microphone unavailable: Permission denied/)).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Record' })).toBeTruthy()
  })

  it('runs before() ahead of the recording', async () => {
    const order: string[] = []
    const before = vi.fn(async () => {
      order.push('before')
    })
    getUserMedia.mockImplementation(async () => {
      order.push('mic')
      return { getTracks: () => [track] }
    })
    render(<Recorder slug="wf" running before={before} />)
    await record()
    expect(order).toEqual(['before', 'mic'])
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
