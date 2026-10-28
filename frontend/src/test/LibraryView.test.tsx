import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { library: vi.fn(), deleteLibraryVersion: vi.fn(), nodes: vi.fn(), libraryVersion: vi.fn() } }
})
vi.mock('../components/CodeEditor', () => ({
  default: ({ value }: { value: string }) => <pre data-testid="code">{value}</pre>,
}))

import { api } from '../api/client'
import LibraryView from '../components/LibraryView'
import { useLibrary } from '../store/library'
import type { LibraryRow } from '../types'

const row = (patch: Partial<LibraryRow>): LibraryRow => ({
  name: 'shout', version: 1, type: 'lib:shout@1', title: 'Shout', description: 'Shouts it',
  effect: 'read', secrets: [{ name: 'TOKEN', set: false }], packages: ['requests==2.32.3'], used_by: [],
  last_ran: null, proposal: null, proposed_by: 'owner', approved_at: 1, ...patch,
})

let rows: LibraryRow[]
beforeEach(() => {
  for (const f of Object.values(api)) vi.mocked(f).mockReset()
  rows = [
    row({}),
    row({
      version: 2, type: 'lib:shout@2', used_by: ['wf-a', 'wf-b'], last_ran: 1_700_000_000, effect: 'write',
      proposed_by: 'operator',
      proposal: { case: { why: 'users want it loud', reach: 'none', effect: 'write' }, replaces: 1 },
    }),
  ]
  vi.mocked(api.library).mockImplementation(async () => rows)
  vi.mocked(api.nodes).mockResolvedValue([])
  vi.mocked(api.libraryVersion).mockResolvedValue({ spec: { code: 'print(2)' } as never, version: 2 })
  useLibrary.setState(useLibrary.getInitialState(), true)
})
afterEach(cleanup)

const card = async (title: RegExp) => (await screen.findByText(title)).closest('.lv-version') as HTMLElement

describe('LibraryView', () => {
  it('lists every version with effect, secrets, packages, used by and last ran', async () => {
    render(<LibraryView onClose={() => {}} />)
    const v1 = await card(/Shout v1/)
    expect(within(v1).getByText('read')).toBeInTheDocument()
    expect(within(v1).getByText('TOKEN (not set)')).toBeInTheDocument()
    expect(within(v1).getByText('requests==2.32.3')).toBeInTheDocument()
    expect(within(v1).getByText('not used')).toBeInTheDocument()
    expect(within(v1).getByText('never ran')).toBeInTheDocument()
    const v2 = await card(/Shout v2/)
    expect(within(v2).getByText('wf-a, wf-b')).toBeInTheDocument()
    expect(within(v2).queryByText('never ran')).toBeNull()
  })

  it('shows the proposal case of a version the operator proposed', async () => {
    render(<LibraryView onClose={() => {}} />)
    const v2 = await card(/Shout v2/)
    expect(within(v2).getByText('users want it loud')).toBeInTheDocument()
    expect(within(v2).getByText(/proposed by operator/)).toBeInTheDocument()
  })

  it('disables Delete on a used version and deletes an unused one', async () => {
    render(<LibraryView onClose={() => {}} />)
    const v2 = await card(/Shout v2/)
    expect(within(v2).getByRole('button', { name: 'Delete' })).toBeDisabled()
    const v1 = await card(/Shout v1/)
    vi.mocked(api.deleteLibraryVersion).mockImplementation(async () => {
      rows = rows.filter((r) => r.version !== 1)
    })
    await userEvent.click(within(v1).getByRole('button', { name: 'Delete' }))
    expect(api.deleteLibraryVersion).toHaveBeenCalledWith('shout', 1)
    await waitFor(() => expect(screen.queryByText(/Shout v1/)).toBeNull())
    expect(api.nodes).toHaveBeenCalled() // the palette's registry is refreshed
  })

  it('names who uses a version when the server answers 409', async () => {
    // the real client over a mocked fetch: the 409 body carries no `detail` key
    const actual = await vi.importActual<typeof import('../api/client')>('../api/client')
    globalThis.fetch = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ used_by: ['late-wf'] }), { status: 409 }),
    ) as unknown as typeof fetch
    vi.mocked(api.deleteLibraryVersion).mockImplementation(actual.api.deleteLibraryVersion)
    render(<LibraryView onClose={() => {}} />)
    const v1 = await card(/Shout v1/)
    await userEvent.click(within(v1).getByRole('button', { name: 'Delete' }))
    expect(await within(v1).findByText(/in use by late-wf/)).toBeInTheDocument()
  })
})
