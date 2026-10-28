import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api/client'
import Choices from '../components/phone/Choices'
import { PhoneFooter } from '../components/phone/PhoneView'
import type { MenuChoice } from '../components/phone/menu'

class FakeRecorder {
  static isTypeSupported = vi.fn(() => true)
  mimeType = 'audio/webm'
  state = 'inactive'
  ondataavailable: ((e: { data: Blob }) => void) | null = null
  onstop: (() => void) | null = null
  onerror: (() => void) | null = null
  start() {
    this.state = 'recording'
  }
  stop() {
    this.state = 'inactive'
    this.ondataavailable?.({ data: new Blob(['abc'], { type: 'audio/webm' }) })
    this.onstop?.()
  }
}

beforeEach(() => {
  vi.stubGlobal('MediaRecorder', FakeRecorder)
  Object.defineProperty(navigator, 'mediaDevices', {
    value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [{ stop: vi.fn(), addEventListener: vi.fn() }] }) },
    configurable: true,
  })
  vi.stubGlobal('isSecureContext', true)
  URL.createObjectURL = vi.fn(() => 'blob:clip')
  URL.revokeObjectURL = vi.fn()
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

const choices: MenuChoice[] = [
  { key: '1', label: 'Yes' },
  { key: '2', label: "Yes, and don't ask again" },
  { key: '3', label: 'No, and tell Claude what to do differently' },
]
const menuLines = [
  'Do you want to run scripts/test-web.sh?',
  '❯ 1. Yes',
  "  2. Yes, and don't ask again",
  '  3. No, and tell Claude what to do differently',
  '',
  'Esc to cancel',
]

describe('Choices', () => {
  it('test_tap_sends_key', async () => {
    const send = vi.spyOn(api, 'sendKey').mockResolvedValue(undefined)
    render(<Choices slug="wf" choices={choices} onSayIt={vi.fn()} />)
    await userEvent.click(screen.getByRole('button', { name: /Yes, and don't ask again/ }))
    expect(send).toHaveBeenCalledWith('wf', '2')
    await userEvent.click(screen.getByRole('button', { name: 'Esc' }))
    expect(send).toHaveBeenLastCalledWith('wf', 'esc')
  })

  it('disables every choice while a key is in flight', async () => {
    let done: () => void = () => undefined
    const send = vi.spyOn(api, 'sendKey').mockReturnValue(new Promise<void>((r) => (done = r)))
    render(<Choices slug="wf" choices={choices} onSayIt={vi.fn()} />)
    await userEvent.click(screen.getByRole('button', { name: /^1\s*Yes$/ }))
    expect((screen.getByRole('button', { name: /^3/ }) as HTMLButtonElement).disabled).toBe(true)
    expect((screen.getByRole('button', { name: 'Esc' }) as HTMLButtonElement).disabled).toBe(true)
    await userEvent.click(screen.getByRole('button', { name: /^3/ }))
    expect(send).toHaveBeenCalledTimes(1)
    done()
    await waitFor(() => expect((screen.getByRole('button', { name: /^3/ }) as HTMLButtonElement).disabled).toBe(false))
  })

  it('shows an error when the key send fails and re-enables the buttons', async () => {
    vi.spyOn(api, 'sendKey').mockRejectedValue(new Error('operator not running'))
    render(<Choices slug="wf" choices={choices} onSayIt={vi.fn()} />)
    await userEvent.click(screen.getByRole('button', { name: /^1/ }))
    expect(await screen.findByText('operator not running')).toBeTruthy()
    expect((screen.getByRole('button', { name: /^1/ }) as HTMLButtonElement).disabled).toBe(false)
  })

  it('Say it calls onSayIt and sends no key', async () => {
    const send = vi.spyOn(api, 'sendKey').mockResolvedValue(undefined)
    const onSayIt = vi.fn()
    render(<Choices slug="wf" choices={choices} onSayIt={onSayIt} />)
    await userEvent.click(screen.getByRole('button', { name: /Say it/ }))
    expect(onSayIt).toHaveBeenCalled()
    expect(send).not.toHaveBeenCalled()
  })
})

describe('PhoneFooter', () => {
  it('test_menu_replaces_recorder', () => {
    const { rerender } = render(<PhoneFooter slug="wf" lines={['hello']} running />)
    expect(screen.getByRole('button', { name: 'Record' })).toBeTruthy()
    rerender(<PhoneFooter slug="wf" lines={menuLines} running />)
    expect(screen.queryByRole('button', { name: 'Record' })).toBeNull()
    expect(screen.getByRole('button', { name: /^1\s*Yes$/ })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Esc' })).toBeTruthy()
    expect(screen.getByRole('button', { name: /Say it/ })).toBeTruthy()
  })

  it('shows no choices when the operator is not running or for numbered prose', () => {
    const { rerender } = render(<PhoneFooter slug="wf" lines={menuLines} running={false} />)
    expect(screen.queryByRole('button', { name: 'Esc' })).toBeNull()
    rerender(<PhoneFooter slug="wf" lines={['1. Install', '2. Build']} running />)
    expect(screen.getByRole('button', { name: 'Record' })).toBeTruthy()
  })

  it('test_say_it_sends_esc_before_voice', async () => {
    const order: string[] = []
    vi.spyOn(api, 'sendKey').mockImplementation(async (_s, k) => void order.push(`key:${k}`))
    let finish: (v: { text: string }) => void = () => undefined
    vi.spyOn(api, 'sendVoice').mockImplementation(() => {
      order.push('voice')
      return new Promise((r) => (finish = r))
    })
    const { rerender } = render(<PhoneFooter slug="wf" lines={menuLines} running />)
    await userEvent.click(screen.getByRole('button', { name: /Say it/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Record' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Stop' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Send' }))
    await waitFor(() => expect(order).toEqual(['key:esc', 'voice']))
    // Esc closed the menu mid-send: the in-flight Recorder must survive.
    rerender(<PhoneFooter slug="wf" lines={['> ']} running />)
    finish({ text: 'do it differently' })
    expect(await screen.findByText('sent: "do it differently"')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Record' })).toBeTruthy()
  })

  it('Back returns from Say it to the choices while the menu is still up', async () => {
    render(<PhoneFooter slug="wf" lines={menuLines} running />)
    await userEvent.click(screen.getByRole('button', { name: /Say it/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Back' }))
    expect(screen.getByRole('button', { name: 'Esc' })).toBeTruthy()
  })

  it('a failed Esc keeps the clip for another Send', async () => {
    vi.spyOn(api, 'sendKey').mockRejectedValue(new Error('no terminal'))
    const voice = vi.spyOn(api, 'sendVoice')
    render(<PhoneFooter slug="wf" lines={menuLines} running />)
    await userEvent.click(screen.getByRole('button', { name: /Say it/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Record' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Stop' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Send' }))
    expect(await screen.findByText('no terminal')).toBeTruthy()
    expect(voice).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: 'Send' })).toBeTruthy()
  })
})
