import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: { telegram: vi.fn(), configureTelegram: vi.fn(), forgetTelegram: vi.fn() },
  }
})

import { ApiError, api } from '../api/client'
import TelegramDialog from '../components/TelegramDialog'
import type { TelegramStatus } from '../types'

const status = (patch: Partial<TelegramStatus> = {}): TelegramStatus => ({
  configured: false,
  paired: false,
  bot: null,
  chat: null,
  pairing_code: null,
  error: null,
  ...patch,
})

beforeEach(() => {
  vi.mocked(api.telegram).mockReset().mockResolvedValue(status())
  vi.mocked(api.configureTelegram).mockReset()
  vi.mocked(api.forgetTelegram).mockReset().mockResolvedValue(undefined)
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

describe('TelegramDialog', () => {
  it('shows the pairing instruction with the code', async () => {
    vi.mocked(api.telegram).mockResolvedValue(status({ configured: true, bot: '@harness_bot', pairing_code: '482913' }))
    render(<TelegramDialog onClose={() => {}} />)
    expect(await screen.findByText('Send /pair 482913 to @harness_bot in Telegram.')).toBeTruthy()
  })

  it('save sends the token and clears the field', async () => {
    vi.mocked(api.configureTelegram).mockResolvedValue(status({ configured: true, bot: '@b', pairing_code: '111' }))
    render(<TelegramDialog onClose={() => {}} />)
    const field = (await screen.findByLabelText('Bot token')) as HTMLInputElement
    expect(field.type).toBe('password')
    fireEvent.change(field, { target: { value: 's3cret' } })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    })
    expect(api.configureTelegram).toHaveBeenCalledWith('s3cret')
    expect(screen.queryByLabelText('Bot token')).toBeNull()
    expect(screen.queryByDisplayValue('s3cret')).toBeNull()
    expect(screen.getByText('Send /pair 111 to @b in Telegram.')).toBeTruthy()
  })

  it('shows a rejected token message and clears the field', async () => {
    vi.mocked(api.configureTelegram).mockRejectedValue(
      new ApiError(400, { error: 'telegram_rejected', message: 'Unauthorized' }),
    )
    render(<TelegramDialog onClose={() => {}} />)
    const field = (await screen.findByLabelText('Bot token')) as HTMLInputElement
    fireEvent.change(field, { target: { value: 'bad' } })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    })
    expect(screen.getByText('Unauthorized')).toBeTruthy()
    expect((screen.getByLabelText('Bot token') as HTMLInputElement).value).toBe('')
  })

  it('paired shows the chat and Forget calls forgetTelegram', async () => {
    vi.mocked(api.telegram).mockResolvedValue(status({ configured: true, paired: true, bot: '@b', chat: 'Antonio' }))
    render(<TelegramDialog onClose={() => {}} />)
    expect(await screen.findByText('Paired with Antonio.')).toBeTruthy()
    vi.mocked(api.telegram).mockResolvedValue(status())
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Forget' }))
    })
    expect(api.forgetTelegram).toHaveBeenCalled()
    expect(await screen.findByLabelText('Bot token')).toBeTruthy()
  })

  it('shows the poller error', async () => {
    vi.mocked(api.telegram).mockResolvedValue(
      status({ configured: true, bot: '@b', pairing_code: '9', error: 'Telegram unreachable' }),
    )
    render(<TelegramDialog onClose={() => {}} />)
    expect(await screen.findByText('Telegram unreachable')).toBeTruthy()
  })

  it('polls every 3 s while unpaired and stops on unmount', async () => {
    vi.useFakeTimers()
    vi.mocked(api.telegram).mockResolvedValue(status({ configured: true, bot: '@b', pairing_code: '9' }))
    const { unmount } = render(<TelegramDialog onClose={() => {}} />)
    await act(async () => {})
    expect(api.telegram).toHaveBeenCalledTimes(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000)
    })
    expect(api.telegram).toHaveBeenCalledTimes(2)
    unmount()
    await vi.advanceTimersByTimeAsync(9000)
    expect(api.telegram).toHaveBeenCalledTimes(2)
  })

  it('stops polling once paired', async () => {
    vi.useFakeTimers()
    vi.mocked(api.telegram)
      .mockResolvedValueOnce(status({ configured: true, bot: '@b', pairing_code: '9' }))
      .mockResolvedValue(status({ configured: true, paired: true, bot: '@b', chat: 'Antonio' }))
    render(<TelegramDialog onClose={() => {}} />)
    await act(async () => {})
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000)
    })
    expect(screen.getByText('Paired with Antonio.')).toBeTruthy()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(9000)
    })
    expect(api.telegram).toHaveBeenCalledTimes(2)
  })

  it('configured but unpaired offers Forget, which goes back to the token field', async () => {
    vi.mocked(api.telegram).mockResolvedValue(status({ configured: true, bot: '@b', pairing_code: '9' }))
    render(<TelegramDialog onClose={() => {}} />)
    await screen.findByText('Send /pair 9 to @b in Telegram.')
    vi.mocked(api.telegram).mockResolvedValue(status())
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Forget' }))
    })
    expect(api.forgetTelegram).toHaveBeenCalled()
    expect(await screen.findByLabelText('Bot token')).toBeTruthy()
  })

  it('a closed pairing window says so instead of /pair null', async () => {
    vi.mocked(api.telegram).mockResolvedValue(status({ configured: true, bot: '@b', pairing_code: null }))
    render(<TelegramDialog onClose={() => {}} />)
    expect(
      await screen.findByText('Pairing closed after too many wrong codes. Forget and save the token again to get a new code.'),
    ).toBeTruthy()
    expect(screen.queryByText(/\/pair/)).toBeNull()
    expect(screen.getByRole('button', { name: 'Forget' })).toBeTruthy()
  })

  it('a successful refresh clears an earlier refresh error', async () => {
    vi.useFakeTimers()
    vi.mocked(api.telegram)
      .mockResolvedValueOnce(status({ configured: true, bot: '@b', pairing_code: '9' }))
      .mockRejectedValueOnce(new Error('backend unreachable'))
      .mockResolvedValue(status({ configured: true, bot: '@b', pairing_code: '9' }))
    render(<TelegramDialog onClose={() => {}} />)
    await act(async () => {})
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000)
    })
    expect(screen.getByText('backend unreachable')).toBeTruthy()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000)
    })
    expect(screen.queryByText('backend unreachable')).toBeNull()
  })
})
