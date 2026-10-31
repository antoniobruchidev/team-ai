import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as client from '../api/client'
import LeftoverStorage from '../components/storage/LeftoverStorage'
import SandboxNotice from '../components/SandboxNotice'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, listLeftoverStorage: vi.fn(), deleteLeftoverStorage: vi.fn(), getSandbox: vi.fn() }
})

beforeEach(() => {
  vi.mocked(client.listLeftoverStorage).mockReset().mockResolvedValue([
    { slug: 'old', node_id: 'inbox', size: 2048 },
  ])
  vi.mocked(client.deleteLeftoverStorage).mockReset().mockResolvedValue()
  vi.mocked(client.getSandbox).mockReset()
})
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('LeftoverStorage', () => {
  it('lists the leftover folders with their sizes', async () => {
    render(<LeftoverStorage onClose={() => {}} />)
    expect(await screen.findByText(/inbox/)).toBeTruthy()
    expect(screen.getByText('2 KB')).toBeTruthy()
  })

  it('asks first, then deletes the folder', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
    render(<LeftoverStorage onClose={() => {}} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Delete' }))
    expect(confirm).toHaveBeenCalledWith('Delete the files of inbox (2 KB)? This cannot be undone.')
    expect(client.deleteLeftoverStorage).toHaveBeenCalledWith('old', 'inbox')
  })

  it('does not delete when the owner says no', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(false)
    render(<LeftoverStorage onClose={() => {}} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Delete' }))
    expect(client.deleteLeftoverStorage).not.toHaveBeenCalled()
  })

  it('says so when there are none', async () => {
    vi.mocked(client.listLeftoverStorage).mockResolvedValue([])
    render(<LeftoverStorage onClose={() => {}} />)
    expect(await screen.findByText('No leftover storage.')).toBeTruthy()
  })
})

describe('SandboxNotice', () => {
  it('says why code nodes cannot run', async () => {
    vi.mocked(client.getSandbox).mockResolvedValue({ available: false, network: false, reason: 'bwrap is missing', network_reason: 'bwrap is missing' })
    render(<SandboxNotice />)
    expect(await screen.findByText('Code nodes cannot run: bwrap is missing')).toBeTruthy()
  })

  it('says why network nodes cannot run when only the network is missing', async () => {
    vi.mocked(client.getSandbox).mockResolvedValue({
      available: true, network: false, reason: null,
      network_reason: 'network helper failed: no nft command to block the home network',
    })
    render(<SandboxNotice />)
    expect(await screen.findByText(
      'Network nodes cannot run: network helper failed: no nft command to block the home network')).toBeTruthy()
  })

  it('shows nothing when all is well, and nothing when the call fails; it asks once', async () => {
    vi.mocked(client.getSandbox).mockResolvedValue({ available: true, network: true, reason: null, network_reason: null })
    const { container, unmount } = render(<SandboxNotice />)
    await vi.waitFor(() => expect(client.getSandbox).toHaveBeenCalledTimes(1))
    expect(container.textContent).toBe('')
    unmount()
    vi.mocked(client.getSandbox).mockRejectedValue(new Error('down'))
    const again = render(<SandboxNotice />)
    await vi.waitFor(() => expect(client.getSandbox).toHaveBeenCalledTimes(2))
    expect(again.container.textContent).toBe('')
  })
})
