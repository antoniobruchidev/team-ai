import { act, cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

vi.mock('../components/settings/SettingsWindow', () => ({
  SettingsWindow: ({ onClose }: { onClose: () => void }) => (
    <div role="dialog" aria-label="Settings">
      <button onClick={onClose}>x</button>
    </div>
  ),
}))
vi.mock('../components/Proposals', () => ({ default: () => null }))
vi.mock('../components/Tickets', () => ({ default: () => null }))
vi.mock('../components/SuperOperator', () => ({ default: () => null }))
vi.mock('../components/SandboxNotice', () => ({ default: () => null }))
vi.mock('../components/WorkflowPicker', () => ({ default: () => null }))

import TopBar from '../components/TopBar'
import { useSuperStatus } from '../store/superStatus'
import type { SuperStatus } from '../types'

afterEach(() => {
  cleanup()
  useSuperStatus.setState({ status: null })
})

const superStatus = (dogs: boolean): SuperStatus => ({
  state: 'idle', pid: 1, started_at: 1, channel: true, session_id: null, unread: 0, dogs, dogs_blocked: null,
})

describe('TopBar', () => {
  it('has a Settings button and no Telegram/GitHub/Routine/Codespaces buttons', () => {
    render(<TopBar />)
    expect(screen.getByRole('button', { name: 'Settings' }).getAttribute('aria-haspopup')).toBe('dialog')
    for (const name of ['Telegram', 'GitHub', 'Routine', 'Codespaces']) {
      expect(screen.queryByRole('button', { name })).toBeNull()
    }
  })

  it('Settings button opens the window', async () => {
    render(<TopBar />)
    expect(screen.queryByRole('dialog', { name: 'Settings' })).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Settings' }))
    expect(screen.getByRole('dialog', { name: 'Settings' })).toBeTruthy()
  })

  it('the top bar shows Dogs out only while it is on', () => {
    render(<TopBar />)
    expect(screen.queryByText('Dogs out')).toBeNull()
    act(() => useSuperStatus.setState({ status: superStatus(true) }))
    expect(screen.getByText('Dogs out')).toHaveAttribute('title', 'The reviewer is deciding approvals in edit workflows')
    act(() => useSuperStatus.setState({ status: superStatus(false) }))
    expect(screen.queryByText('Dogs out')).toBeNull()
  })
})
