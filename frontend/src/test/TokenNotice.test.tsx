import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { tokenNotice: vi.fn(), closeTokenNotice: vi.fn() } }
})

import { api } from '../api/client'
import TokenNotice from '../components/TokenNotice'

const TEXT =
  'TeamAI no longer keeps a Claude token. The one saved in Settings > Codespaces was deleted. A backup from an upgrade ' +
  'may still hold it. If you use that token nowhere else, for example not as the GitHub secret for builds, also revoke ' +
  'it in your Claude account: see “The old Claude token” in the Codespaces guide.'

beforeEach(() => {
  vi.mocked(api.tokenNotice).mockReset().mockResolvedValue({ due: true })
  vi.mocked(api.closeTokenNotice).mockReset().mockResolvedValue(undefined)
})
afterEach(cleanup)

const show = async () => {
  await act(async () => {
    render(<TokenNotice />)
  })
}
const ok = async () => {
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'OK' }))
  })
}

describe('TokenNotice', () => {
  it('says that the token was deleted, until OK', async () => {
    await show()
    expect(screen.getByRole('status')).toHaveTextContent(TEXT)
    await ok()
    expect(api.closeTokenNotice).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('status')).toBeNull()
  })

  it('shows nothing when it is not due', async () => {
    vi.mocked(api.tokenNotice).mockResolvedValue({ due: false })
    await show()
    expect(screen.queryByRole('status')).toBeNull()
  })

  it('shows nothing when the server cannot say', async () => {
    vi.mocked(api.tokenNotice).mockRejectedValue(new Error('down'))
    await show()
    expect(screen.queryByRole('status')).toBeNull()
  })

  it('stays, with the reason, when it could not be closed', async () => {
    vi.mocked(api.closeTokenNotice).mockRejectedValue(new Error('no connection'))
    await show()
    await ok()
    expect(screen.getByRole('status')).toHaveTextContent('no longer keeps a Claude token')
    expect(screen.getByRole('alert')).toHaveTextContent('no connection')
  })
})
