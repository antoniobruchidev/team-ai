import { cleanup, render, screen } from '@testing-library/react'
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

afterEach(cleanup)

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
})
