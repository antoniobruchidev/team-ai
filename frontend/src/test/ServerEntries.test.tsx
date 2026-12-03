import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: { services: vi.fn() },
    deployerApi: { putService: vi.fn(), deleteService: vi.fn(), putFolder: vi.fn(), deleteFolder: vi.fn() },
  }
})

import { ApiError, api, deployerApi } from '../api/client'
import { ServerEntries } from '../components/settings/ServerEntries'
import type { DeployServer } from '../types'

const SERVER: DeployServer = {
  name: 'srv',
  state: 'connected',
  folders: [{ name: 'site-content', path: '/srv/site/content' }],
  services: [
    { id: 'site-qdrant', address: '127.0.0.1:6343', takes_key: true, absent: false },
    { id: 'whisper', address: null, takes_key: false, absent: true },
  ],
}

function setup() {
  const onChanged = vi.fn()
  render(<ServerEntries server={SERVER} onChanged={onChanged} />)
  return { onChanged }
}

beforeEach(() => {
  vi.mocked(api.services).mockReset()
  vi.mocked(deployerApi.putService).mockReset()
  vi.mocked(deployerApi.deleteService).mockReset()
  vi.mocked(deployerApi.putFolder).mockReset().mockResolvedValue({} as never)
  vi.mocked(deployerApi.deleteFolder).mockReset().mockResolvedValue(undefined)
  vi.mocked(api.services).mockResolvedValue({ providers: [], services: [], local_services: [{ id: 'site-qdrant' }, { id: 'whisper' }], errors: [] } as never)
  vi.mocked(deployerApi.putService).mockResolvedValue({} as never)
  vi.mocked(deployerApi.deleteService).mockResolvedValue(undefined)
})
afterEach(cleanup)

describe('ServerEntries', () => {
  it('lists one row per entry and says an absent one is not on this server', () => {
    setup()
    expect(screen.getByText('site-qdrant')).toBeInTheDocument()
    expect(screen.getByText(/127\.0\.0\.1:6343 · takes a key/)).toBeInTheDocument()
    expect(screen.getByText('whisper')).toBeInTheDocument()
    expect(screen.getByText('not on this server')).toBeInTheDocument()
    const services = within(screen.getByRole('group', { name: 'Services on srv' }))
    expect(services.getByText('Changes reach a package at its next deploy, update or settings push.')).toBeInTheDocument()
  })

  it('says under the Folders list too when changes reach a package', () => {
    setup()
    const folders = within(screen.getByRole('group', { name: 'Folders on srv' }))
    expect(folders.getByText('Changes reach a package at its next deploy, update or settings push.')).toBeInTheDocument()
  })

  it('locks the service id while editing an entry, so a save never makes a second one', async () => {
    setup()
    await userEvent.click(screen.getByRole('button', { name: 'Edit site-qdrant' }))
    expect(screen.getByLabelText('Service id')).toBeDisabled()
    expect(screen.getByLabelText('Service id')).toHaveValue('site-qdrant')
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await userEvent.click(screen.getByRole('button', { name: 'Add a service' }))
    expect(screen.getByLabelText('Service id')).toBeEnabled() // a new entry names its id
  })

  it('adds a reachable service with its address and key flag, then reports the change', async () => {
    const { onChanged } = setup()
    await userEvent.click(screen.getByRole('button', { name: 'Add a service' }))
    await userEvent.type(screen.getByLabelText('Service id'), 'site-qdrant')
    await userEvent.type(screen.getByLabelText('Address'), '127.0.0.1:6343')
    await userEvent.click(screen.getByLabelText('Takes a key'))
    await userEvent.click(screen.getByRole('button', { name: 'Save service' }))
    expect(deployerApi.putService).toHaveBeenCalledWith('srv', 'site-qdrant', { address: '127.0.0.1:6343', takes_key: true, absent: false })
    expect(onChanged).toHaveBeenCalled()
  })

  it("offers the owner's local service ids", async () => {
    setup()
    await userEvent.click(screen.getByRole('button', { name: 'Add a service' }))
    await waitFor(() => expect(document.querySelectorAll('datalist option')).toHaveLength(2))
  })

  it('"Not on this server" hides the address and sends no address', async () => {
    setup()
    await userEvent.click(screen.getByRole('button', { name: 'Add a service' }))
    await userEvent.type(screen.getByLabelText('Service id'), 'other')
    await userEvent.click(screen.getByLabelText('Not on this server'))
    expect(screen.queryByLabelText('Address')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Save service' }))
    expect(deployerApi.putService).toHaveBeenCalledWith('srv', 'other', { absent: true, takes_key: false })
  })

  it("shows an API refusal's text and keeps the form open", async () => {
    vi.mocked(deployerApi.putService).mockRejectedValue(new ApiError(422, { message: "192.168.1.10 is on the home network; a server can't reach it" }))
    const { onChanged } = setup()
    await userEvent.click(screen.getByRole('button', { name: 'Add a service' }))
    await userEvent.type(screen.getByLabelText('Service id'), 'x')
    await userEvent.type(screen.getByLabelText('Address'), '192.168.1.10:1')
    await userEvent.click(screen.getByRole('button', { name: 'Save service' }))
    expect(await screen.findByText(/home network/)).toBeInTheDocument()
    expect(screen.getByLabelText('Address')).toBeInTheDocument()
    expect(onChanged).not.toHaveBeenCalled()
  })

  it('Remove deletes the entry', async () => {
    const { onChanged } = setup()
    await userEvent.click(screen.getByRole('button', { name: 'Remove whisper' }))
    expect(deployerApi.deleteService).toHaveBeenCalledWith('srv', 'whisper')
    expect(onChanged).toHaveBeenCalled()
  })

  it('lists the folders, adds one, and removes one', async () => {
    const { onChanged } = setup()
    expect(screen.getByText('site-content')).toBeInTheDocument()
    expect(screen.getByText('/srv/site/content')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Add a folder' }))
    await userEvent.type(screen.getByLabelText('Folder name'), 'site-content')
    await userEvent.type(screen.getByLabelText('Folder path'), '/srv/site/content')
    await userEvent.click(screen.getByRole('button', { name: 'Save folder' }))
    expect(deployerApi.putFolder).toHaveBeenCalledWith('srv', 'site-content', '/srv/site/content')
    await waitFor(() => expect(onChanged).toHaveBeenCalled())
    await userEvent.click(screen.getByRole('button', { name: 'Remove folder site-content' }))
    expect(deployerApi.deleteFolder).toHaveBeenCalledWith('srv', 'site-content')
  })

  it('shows a refused path with its reason and locks the name while editing', async () => {
    vi.mocked(deployerApi.putFolder).mockRejectedValue(new ApiError(422, { message: 'the path must be absolute' }))
    setup()
    await userEvent.click(screen.getByRole('button', { name: 'Edit folder site-content' }))
    expect(screen.getByLabelText('Folder name')).toBeDisabled()
    await userEvent.clear(screen.getByLabelText('Folder path'))
    await userEvent.type(screen.getByLabelText('Folder path'), 'relative')
    await userEvent.click(screen.getByRole('button', { name: 'Save folder' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('the path must be absolute')
  })
})
