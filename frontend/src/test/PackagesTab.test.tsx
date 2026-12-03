import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: {
      workflows: vi.fn(),
      packages: vi.fn(),
      packageInstances: vi.fn(),
      buildPackage: vi.fn(),
      addPackageInstance: vi.fn(),
      deletePackageInstance: vi.fn(),
      packageArchiveUrl: (slug: string, v: number) => `/api/packages/${slug}/${v}/archive`,
    },
  }
})

import { ApiError, api } from '../api/client'
import { PackagesTab } from '../components/settings/PackagesTab'

// 2025-11-22 in unix seconds: a milliseconds mix-up would land in 1970.
const BUILD = { slug: 'box', version: 2, revision: 7, built_at: 1763800000, size: 20480, manifest: { nodes: [{}, {}, {}] } }
const INSTANCE = {
  name: 'box-1', slug: 'box', version: 2, state: 'failing', created_at: 1763800000, last_beat_at: 1763800300, last_ok_at: null,
}

beforeEach(() => {
  for (const f of [api.workflows, api.packages, api.packageInstances, api.buildPackage, api.addPackageInstance, api.deletePackageInstance])
    vi.mocked(f).mockReset()
  vi.mocked(api.workflows).mockResolvedValue([{ slug: 'box', name: 'Box agent' }] as never)
  vi.mocked(api.packages).mockResolvedValue([BUILD])
  vi.mocked(api.packageInstances).mockResolvedValue([INSTANCE] as never)
})
afterEach(cleanup)

describe('PackagesTab', () => {
  it('lists a build with its details and a download link, and renders epoch seconds as 2025', async () => {
    render(<PackagesTab />)
    const card = within(await screen.findByRole('group', { name: 'Builds of box' }))
    expect(card.getByText(/v2 · revision 7/)).toBeInTheDocument()
    expect(card.getByText(/3 nodes/)).toBeInTheDocument()
    expect(card.getByText(/20 KB/)).toBeInTheDocument()
    expect(card.getByText(/2025/)).toBeInTheDocument()
    expect(card.getByRole('link', { name: 'Download' })).toHaveAttribute('href', '/api/packages/box/2/archive')
    const inst = within(screen.getByRole('group', { name: 'Instance box-1' }))
    expect(inst.getByText('box v2')).toBeInTheDocument()
    expect(inst.getByText('failing')).toBeInTheDocument()
    expect(inst.getByText(/2025/)).toBeInTheDocument()
  })

  it('says how many Display nodes a build left out', async () => {
    vi.mocked(api.packages).mockResolvedValue([{ ...BUILD, manifest: { nodes: [{}], left_out: ['a/display', 'b/display'] } }])
    render(<PackagesTab />)
    const card = within(await screen.findByRole('group', { name: 'Builds of box' }))
    expect(card.getByText('2 Display nodes left out')).toBeInTheDocument()
  })

  it('shows a refusal as its problems list', async () => {
    vi.mocked(api.buildPackage).mockRejectedValue(new ApiError(422, { problems: ['node a has no pin', 'no Webhook node'] }))
    render(<PackagesTab />)
    await screen.findByRole('group', { name: 'Builds of box' })
    await userEvent.click(screen.getByRole('button', { name: 'Package' }))
    expect(api.buildPackage).toHaveBeenCalledWith('box')
    expect(await screen.findByText('node a has no pin')).toBeInTheDocument()
    expect(screen.getByText('no Webhook node')).toBeInTheDocument()
  })

  it('shows the instance secret once and clears it when the box closes', async () => {
    vi.mocked(api.addPackageInstance).mockResolvedValue({ ...INSTANCE, name: 'box-2', secret: 'inst-s3cret' } as never)
    render(<PackagesTab />)
    await screen.findByRole('group', { name: 'Builds of box' })
    await userEvent.type(screen.getByLabelText('Instance name'), 'box-2')
    await userEvent.click(screen.getByRole('button', { name: 'Add instance' }))
    expect(api.addPackageInstance).toHaveBeenCalledWith('box-2', 'box', 2)
    expect(await screen.findByText('inst-s3cret')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Close secret' }))
    expect(screen.queryByText('inst-s3cret')).toBeNull()
  })

  it('says a taken name is taken', async () => {
    vi.mocked(api.addPackageInstance).mockRejectedValue(new ApiError(409, 'an instance with this name exists'))
    render(<PackagesTab />)
    await screen.findByRole('group', { name: 'Builds of box' })
    await userEvent.type(screen.getByLabelText('Instance name'), 'box-1')
    await userEvent.click(screen.getByRole('button', { name: 'Add instance' }))
    expect(await screen.findByText('an instance named box-1 exists')).toBeInTheDocument()
  })

  it('deletes an instance only after confirmation', async () => {
    render(<PackagesTab />)
    const inst = within(await screen.findByRole('group', { name: 'Instance box-1' }))
    await userEvent.click(inst.getByRole('button', { name: 'Delete' }))
    expect(api.deletePackageInstance).not.toHaveBeenCalled()
    await userEvent.click(inst.getByRole('button', { name: 'Confirm delete instance' }))
    expect(api.deletePackageInstance).toHaveBeenCalledWith('box-1')
  })

  it('Refresh reloads builds and instances', async () => {
    render(<PackagesTab />)
    await screen.findByRole('group', { name: 'Builds of box' })
    await userEvent.click(screen.getByRole('button', { name: 'Refresh' }))
    expect(api.packages).toHaveBeenCalledTimes(2)
    expect(api.packageInstances).toHaveBeenCalledTimes(2)
  })

  it('shows a pydantic 422 as the backend message', async () => {
    vi.mocked(api.addPackageInstance).mockRejectedValue(
      new ApiError(422, [{ type: 'value_error', loc: ['body', 'name'], msg: 'Value error, bad name' }]),
    )
    render(<PackagesTab />)
    await screen.findByRole('group', { name: 'Builds of box' })
    await userEvent.type(screen.getByLabelText('Instance name'), 'box-2')
    await userEvent.click(screen.getByRole('button', { name: 'Add instance' }))
    expect(await screen.findByText('Value error, bad name')).toBeInTheDocument()
  })

  it('shows an object body by its hint', async () => {
    vi.mocked(api.addPackageInstance).mockRejectedValue(
      new ApiError(403, { error: 'monitor_mode', hint: 'only the owner can switch the mode, from the canvas' }),
    )
    render(<PackagesTab />)
    await screen.findByRole('group', { name: 'Builds of box' })
    await userEvent.type(screen.getByLabelText('Instance name'), 'box-2')
    await userEvent.click(screen.getByRole('button', { name: 'Add instance' }))
    expect(await screen.findByText(/only the owner can switch the mode/)).toBeInTheDocument()
  })

  it('refuses a bad instance name before any request', async () => {
    render(<PackagesTab />)
    await screen.findByRole('group', { name: 'Builds of box' })
    await userEvent.type(screen.getByLabelText('Instance name'), 'Bad_Name')
    await userEvent.click(screen.getByRole('button', { name: 'Add instance' }))
    expect(await screen.findByText(/a lowercase letter then up to 23/)).toBeInTheDocument()
    expect(api.addPackageInstance).not.toHaveBeenCalled()
  })
})
