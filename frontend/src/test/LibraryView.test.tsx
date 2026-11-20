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
const openFamily = async (name: string) => userEvent.click(await screen.findByRole('button', { name: new RegExp(`^. ${name}`) }))
const details = async (v: HTMLElement) => userEvent.click(within(v).getAllByRole('button')[0])

describe('LibraryView', () => {
  it('keeps families collapsed until opened, unsorted last', async () => {
    rows = [
      ...rows,
      row({ name: 'comfy', type: 'lib:comfy@1', title: 'Comfy', family: 'image-render', variant: 'comfyui',
            registry_name: 'image-render[comfyui][v1]' }),
    ]
    render(<LibraryView onClose={() => {}} />)
    const heads = await screen.findAllByRole('button', { expanded: false })
    expect(heads.map((b) => b.textContent)).toEqual(['▸ image-render 1 variant', '▸ unsorted 1 variant'])
    expect(screen.queryByText('image-render[comfyui][v1]')).toBeNull()
    await openFamily('image-render')
    expect(screen.getByText('image-render[comfyui][v1]')).toBeInTheDocument()
  })

  it('shows the newest version and folds the older ones', async () => {
    render(<LibraryView onClose={() => {}} />)
    await openFamily('unsorted')
    const older = screen.getByText('Older versions (1)').closest('details') as HTMLElement
    expect(within(older).getByText(/Shout v1/)).toBeInTheDocument()
    expect((await card(/Shout v2/)).closest('details')).toBeNull()
  })

  it('search finds a version by its registry name and opens its family', async () => {
    rows = [row({ name: 'comfy', type: 'lib:comfy@1', title: 'Comfy', family: 'image-render', variant: 'comfyui',
                  registry_name: 'image-render[comfyui][v1]' }), ...rows]
    render(<LibraryView onClose={() => {}} />)
    await userEvent.type(await screen.findByRole('searchbox', { name: 'Search the library' }), 'comfyui')
    expect(screen.getByText('image-render[comfyui][v1]')).toBeInTheDocument()
    expect(screen.queryByText(/Shout v2/)).toBeNull()
  })

  it('closes with the ✕ button and with Escape', async () => {
    const onClose = vi.fn()
    render(<LibraryView onClose={onClose} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Close Node library' }))
    await userEvent.keyboard('{Escape}')
    expect(onClose).toHaveBeenCalledTimes(2)
  })

  it('details show effect, secrets, packages, used by and last ran', async () => {
    render(<LibraryView onClose={() => {}} />)
    await openFamily('unsorted')
    const v1 = await card(/Shout v1/)
    await details(v1)
    expect(within(v1).getByText('read')).toBeInTheDocument()
    expect(within(v1).getByText('TOKEN (not set)')).toBeInTheDocument()
    expect(within(v1).getByText('requests==2.32.3')).toBeInTheDocument()
    expect(within(v1).getByText('never ran')).toBeInTheDocument()
    const v2 = await card(/Shout v2/)
    await details(v2)
    expect(within(v2).getAllByText('wf-a, wf-b').length).toBeGreaterThan(0)
    expect(within(v2).queryByText('never ran')).toBeNull()
    expect(within(v2).getByText('users want it loud')).toBeInTheDocument()
    expect(within(v2).getByText(/proposed by operator/)).toBeInTheDocument()
  })

  it('every version has Show code and Delete; Delete is off on a used version', async () => {
    render(<LibraryView onClose={() => {}} />)
    await openFamily('unsorted')
    const v2 = await card(/Shout v2/)
    expect(within(v2).getByRole('button', { name: 'Delete' })).toBeDisabled()
    await userEvent.click(within(v2).getByRole('button', { name: 'Show code' }))
    expect(await within(v2).findByRole('table', { name: 'Code changes' })).toBeInTheDocument()
    const v1 = await card(/Shout v1/)
    vi.mocked(api.deleteLibraryVersion).mockImplementation(async () => {
      rows = rows.filter((r) => r.version !== 1)
    })
    await userEvent.click(within(v1).getByRole('button', { name: 'Delete' }))
    expect(api.deleteLibraryVersion).toHaveBeenCalledWith('shout', 1)
    await waitFor(() => expect(screen.queryByText(/Shout v1/)).toBeNull())
    expect(api.nodes).toHaveBeenCalled() // the palette's registry is refreshed
  })

  it('a variant whose last version is deleted disappears, and its family with it', async () => {
    rows = [row({ name: 'comfy', type: 'lib:comfy@1', title: 'Comfy', family: 'image-render', variant: 'comfyui',
                  registry_name: 'image-render[comfyui][v1]' })]
    render(<LibraryView onClose={() => {}} />)
    await openFamily('image-render')
    vi.mocked(api.deleteLibraryVersion).mockImplementation(async () => {
      rows = []
    })
    await userEvent.click(within(await card(/image-render\[comfyui\]/)).getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(screen.queryByRole('button', { name: /image-render/ })).toBeNull())
  })

  it('names who uses a version when the server answers 409', async () => {
    // the real client over a mocked fetch: the 409 body carries no `detail` key
    const actual = await vi.importActual<typeof import('../api/client')>('../api/client')
    globalThis.fetch = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ used_by: ['late-wf'] }), { status: 409 }),
    ) as unknown as typeof fetch
    vi.mocked(api.deleteLibraryVersion).mockImplementation(actual.api.deleteLibraryVersion)
    render(<LibraryView onClose={() => {}} />)
    await openFamily('unsorted')
    const v1 = await card(/Shout v1/)
    await userEvent.click(within(v1).getByRole('button', { name: 'Delete' }))
    expect(await within(v1).findByText(/in use by late-wf/)).toBeInTheDocument()
  })

  it('names the master nodes that pin a version when the server refuses with pinned_by', async () => {
    const actual = await vi.importActual<typeof import('../api/client')>('../api/client')
    globalThis.fetch = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ pinned_by: ['image[comfyui][v1]', 'image[comfyui][v2]'] }), { status: 409 }),
    ) as unknown as typeof fetch
    vi.mocked(api.deleteLibraryVersion).mockImplementation(actual.api.deleteLibraryVersion)
    render(<LibraryView onClose={() => {}} />)
    await openFamily('unsorted')
    const v1 = await card(/Shout v1/)
    await userEvent.click(within(v1).getByRole('button', { name: 'Delete' }))
    expect(await within(v1).findByText('used inside image[comfyui][v1], image[comfyui][v2]')).toBeInTheDocument()
  })
})
