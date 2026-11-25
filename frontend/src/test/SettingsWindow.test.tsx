import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: {
      telegram: vi.fn().mockResolvedValue({ configured: false, paired: false, bot: null, chat: null, pairing_code: null, error: null }),
      github: vi.fn().mockResolvedValue({ configured: false, repo: null, auth: 'subscription', error: null }),
      routineStatus: vi.fn().mockResolvedValue({ configured: false }),
      codespaces: vi.fn().mockResolvedValue({}),
    },
  }
})

import { SettingsWindow } from '../components/settings/SettingsWindow'

beforeEach(() => localStorage.clear())
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

const selected = () => screen.getAllByRole('tab').filter((t) => t.getAttribute('aria-selected') === 'true').map((t) => t.textContent)

describe('SettingsWindow', () => {
  it('opens on Models and lists the tabs in order', () => {
    render(<SettingsWindow onClose={() => {}} />)
    expect(screen.getByRole('dialog', { name: 'Settings' }).getAttribute('aria-modal')).toBe('true')
    expect(screen.getAllByRole('tab').map((t) => t.textContent)).toEqual(['Models', 'Services', 'Agents', 'Webhooks', 'Packages', 'Deployed', 'Devices', 'Moves', 'Telegram', 'GitHub', 'Routine', 'Codespaces'])
    expect(selected()).toEqual(['Models'])
  })

  it('remembers the last tab', async () => {
    const first = render(<SettingsWindow onClose={() => {}} />)
    await userEvent.click(screen.getByRole('tab', { name: 'GitHub' }))
    first.unmount()
    render(<SettingsWindow onClose={() => {}} />)
    expect(selected()).toEqual(['GitHub'])
  })

  it('survives localStorage that throws', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('blocked')
    })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('blocked')
    })
    render(<SettingsWindow onClose={() => {}} />)
    expect(selected()).toEqual(['Models'])
    await userEvent.click(screen.getByRole('tab', { name: 'Routine' }))
    expect(selected()).toEqual(['Routine'])
  })

  it('Escape closes', async () => {
    const onClose = vi.fn()
    render(<SettingsWindow onClose={onClose} />)
    await userEvent.click(screen.getByRole('tab', { name: 'Telegram' }))
    await userEvent.keyboard('{Escape}')
    expect(onClose).toHaveBeenCalled()
  })

  it.each(['Models', 'Services', 'Telegram'])('the header close button closes on %s', async (name) => {
    const onClose = vi.fn()
    render(<SettingsWindow onClose={onClose} />)
    await userEvent.click(screen.getByRole('tab', { name }))
    await userEvent.click(screen.getByRole('button', { name: 'Close Settings' }))
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})
