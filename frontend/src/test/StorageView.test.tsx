import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as client from '../api/client'
import StorageBody from '../components/storage/StorageBody'
import StorageView from '../components/storage/StorageView'
import { useRun } from '../store/run'
import { useWorkflow } from '../store/workflow'
import { useToasts } from '../store/toasts'
import type { StorageFile, Workflow } from '../types'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, listStorage: vi.fn(), uploadStorage: vi.fn(), deleteStorageFile: vi.fn() }
})

const file = (name: string, kind: StorageFile['kind'], size = 100, modified = 1000): StorageFile => ({ name, kind, size, modified })
const listing = (files: StorageFile[]) => ({ files, total: files.length, cut: false })

beforeEach(() => {
  vi.mocked(client.listStorage).mockReset()
  vi.mocked(client.uploadStorage).mockReset().mockResolvedValue()
  vi.mocked(client.deleteStorageFile).mockReset().mockResolvedValue()
  globalThis.fetch = vi.fn().mockResolvedValue(new Response('l1\nl2\nl3\nl4\nl5\nl6\nl7')) as unknown as typeof fetch
})
afterEach(() => vi.restoreAllMocks())

/** Under a loaded full run the default 1 s wait was too short for the fake-timer tests (flaky once in four). */
const SLOW = { timeout: 5000 }

describe('StorageView', () => {
  it('lists the files with human sizes', async () => {
    vi.mocked(client.listStorage).mockResolvedValue(
      listing([file('big.bin', 'other', 1.5 * 1024 * 1024), file('small.bin', 'other', 12)]),
    )
    render(<StorageView slug="wf" nodeId="st" managed />)
    expect(await screen.findByText('big.bin')).toBeInTheDocument()
    expect(screen.getByText('1.5 MB')).toBeInTheDocument()
    expect(screen.getByText('12 B')).toBeInTheDocument()
  })

  it('previews an image with its thumbnail, not the file', async () => {
    vi.mocked(client.listStorage).mockResolvedValue(listing([file('d/p.png', 'image')]))
    render(<StorageView slug="wf" nodeId="st" managed />)
    const img = await screen.findByRole('img')
    await waitFor(() => expect(img).toHaveAttribute('src', client.storageThumbUrl('wf', 'st', 'd/p.png')))
    expect(client.storageThumbUrl('wf', 'st', 'd/p.png')).toBe('/api/workflows/wf/storage/st/thumbs/d/p.png')
    expect(screen.getByRole('link', { name: /download/i })).toHaveAttribute('href', client.storageFileUrl('wf', 'st', 'd/p.png'))
  })

  it('shows audio and video players, and no img for an svg', async () => {
    vi.mocked(client.listStorage).mockResolvedValue(
      listing([file('a.mp3', 'audio'), file('v.mp4', 'video'), file('x.svg', 'image')]),
    )
    const { container } = render(<StorageView slug="wf" nodeId="st" managed />)
    await screen.findByText('a.mp3')
    expect(container.querySelector('audio')).toHaveAttribute('preload', 'none')
    const video = container.querySelector('video')!
    expect(video).toHaveAttribute('preload', 'none')
    await waitFor(() => expect(video).toHaveAttribute('poster', client.storageThumbUrl('wf', 'st', 'v.mp4')))
    expect(video).toHaveAttribute('src', client.storageFileUrl('wf', 'st', 'v.mp4'))
    expect(container.querySelector('img')).toBeNull()
    expect(screen.getByText('x.svg')).toBeInTheDocument()
  })

  it('shows the first 5 lines of a text file, fetched with a Range header, as plain text', async () => {
    vi.mocked(client.listStorage).mockResolvedValue(listing([file('n.md', 'text')]))
    globalThis.fetch = vi.fn().mockResolvedValue(new Response('<b>l1</b>\nl2\nl3\nl4\nl5\nl6')) as unknown as typeof fetch
    const { container } = render(<StorageView slug="wf" nodeId="st" managed />)
    const pre = await waitFor(() => {
      const el = container.querySelector('pre')
      expect(el).not.toBeNull()
      return el as HTMLElement
    })
    expect(pre.textContent).toBe('<b>l1</b>\nl2\nl3\nl4\nl5')
    expect(pre.querySelector('b')).toBeNull()
    const [url, init] = vi.mocked(globalThis.fetch).mock.calls[0]
    expect(url).toBe(client.storageFileUrl('wf', 'st', 'n.md'))
    expect((init as RequestInit).headers).toMatchObject({ Range: 'bytes=0-2047' })
  })

  it('uploads each chosen file, then lists again', async () => {
    vi.mocked(client.listStorage).mockResolvedValue(listing([]))
    const { container } = render(<StorageView slug="wf" nodeId="st" managed />)
    await waitFor(() => expect(client.listStorage).toHaveBeenCalledTimes(1))
    expect(screen.getByRole('button', { name: 'Upload' })).toBeInTheDocument()
    const input = container.querySelector('input[type="file"]') as HTMLInputElement
    expect(input.multiple).toBe(true)
    const a = new File(['a'], 'a.txt')
    const b = new File(['b'], 'b.txt')
    await userEvent.upload(input, [a, b])
    await waitFor(() => expect(client.uploadStorage).toHaveBeenCalledTimes(2))
    expect(client.uploadStorage).toHaveBeenCalledWith('wf', 'st', a)
    await waitFor(() => expect(client.listStorage).toHaveBeenCalledTimes(2))
  })

  it('asks before deleting', async () => {
    vi.mocked(client.listStorage).mockResolvedValue(listing([file('a.bin', 'other')]))
    const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
    render(<StorageView slug="wf" nodeId="st" managed />)
    await userEvent.click(await screen.findByRole('button', { name: 'Delete' }))
    expect(client.deleteStorageFile).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: 'Delete' }))
    expect(confirm).toHaveBeenCalledTimes(2)
    await waitFor(() => expect(client.deleteStorageFile).toHaveBeenCalledWith('wf', 'st', 'a.bin'))
  })

  it('has no Upload or Delete when not managed', async () => {
    vi.mocked(client.listStorage).mockResolvedValue(listing([file('a.bin', 'other')]))
    render(<StorageView slug="wf" nodeId="st" managed={false} />)
    await screen.findByText('a.bin')
    expect(screen.queryByRole('button', { name: 'Upload' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Delete' })).toBeNull()
  })

  it('filters by name, newest first', async () => {
    vi.mocked(client.listStorage).mockResolvedValue(
      listing([file('c2_end.png', 'image', 1, 10), file('c2_end.take1.png', 'image', 1, 30), file('other.bin', 'other', 1, 20)]),
    )
    const { container } = render(<StorageView slug="wf" nodeId="st" managed />)
    await screen.findByText('other.bin')
    expect([...container.querySelectorAll('.storage-name')].map((e) => e.textContent)).toEqual(['c2_end.take1.png', 'other.bin', 'c2_end.png'])
    await userEvent.type(screen.getByRole('searchbox', { name: 'Filter files' }), 'TAKE1')
    expect(screen.queryByText('other.bin')).toBeNull()
    expect(screen.getByText('c2_end.take1.png')).toBeInTheDocument()
    expect(screen.getByText('1 of 3 shown')).toBeInTheDocument()
  })

  it('opens an image full size and closes it again', async () => {
    vi.mocked(client.listStorage).mockResolvedValue(listing([file('d/p.png', 'image', 100, 20), file('v.mp4', 'video', 100, 10)]))
    render(<StorageView slug="wf" nodeId="st" managed />)
    await userEvent.click((await screen.findAllByRole('button', { name: 'Open' }))[0])
    const dialog = screen.getByRole('dialog', { name: 'd/p.png' })
    expect(dialog.querySelector('img')).toHaveAttribute('src', client.storageFileUrl('wf', 'st', 'd/p.png'))
    await userEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('says why a listing failed', async () => {
    vi.mocked(client.listStorage).mockRejectedValue(new client.ApiError(409, 'the folder is not approved yet'))
    render(<StorageView slug="wf" nodeId="st" managed />)
    expect(await screen.findByText('Could not list the files: the folder is not approved yet')).toBeInTheDocument()
  })
})

describe('StorageBody', () => {
  beforeEach(() => {
    useWorkflow.setState({ workflow: { slug: 'wf' } as Workflow })
    useRun.setState({ status: 'running' })
    vi.spyOn(client.api, 'storageVolume').mockRejectedValue(new client.ApiError(404, 'no volume'))
  })

  it('shows the 3 newest files and a count, and refreshes when the run finishes', async () => {
    const five = ['e', 'd', 'c', 'b', 'a'].map((n) => file(`${n}.bin`, 'other'))
    vi.mocked(client.listStorage).mockResolvedValue(listing(five))
    render(<StorageBody nodeId="st" managed />)
    expect(await screen.findByText('e.bin')).toBeInTheDocument()
    expect(screen.getByText('c.bin')).toBeInTheDocument()
    expect(screen.queryByText('b.bin')).toBeNull()
    expect(screen.getByText('5 files')).toBeInTheDocument()
    expect(client.listStorage).toHaveBeenCalledTimes(1)
    act(() => useRun.setState({ status: 'completed' }))
    await waitFor(() => expect(client.listStorage).toHaveBeenCalledTimes(2))
  })

  it('All files opens every file, with a filter box', async () => {
    const five = ['e', 'd', 'c', 'b', 'a'].map((n) => file(`${n}.bin`, 'other'))
    vi.mocked(client.listStorage).mockResolvedValue(listing(five))
    render(<StorageBody nodeId="st" managed />)
    await userEvent.click(await screen.findByRole('button', { name: 'All files' }))
    expect(await screen.findAllByText('a.bin')).toHaveLength(1)
    expect(screen.getByRole('searchbox', { name: 'Filter files' })).toBeInTheDocument()
  })
})

describe('StorageBody on a server folder', () => {
  beforeEach(() => {
    useWorkflow.setState({ workflow: { slug: 'wf' } as Workflow })
    vi.spyOn(client.api, 'storageVolume').mockRejectedValue(new client.ApiError(404, 'no volume'))
  })

  it('names the folder and offers no files, upload or Delete, and asks the backend nothing', async () => {
    render(<StorageBody nodeId="st" managed={false} serverFolder={{ server: 'srv', folder: 'site-content' }} />)
    expect(screen.getByText('On srv: site-content · read-only')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Upload' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Delete' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'All files' })).toBeNull()
    await Promise.resolve()
    expect(client.listStorage).not.toHaveBeenCalled()
    expect(client.api.storageVolume).not.toHaveBeenCalled()
  })

  it('asks to choose a folder while the server or folder is empty', () => {
    render(<StorageBody nodeId="st" managed={false} serverFolder={{ server: 'srv', folder: '' }} />)
    expect(screen.getByText("Choose a server folder in the node's settings.")).toBeTruthy()
  })
})

describe('StorageBody wired into a Docker service', () => {
  const MB = 1024 * 1024
  const wired = () =>
    useWorkflow.setState({
      workflow: {
        slug: 'wf',
        nodes: [
          { id: 'st', type: 'storage', title: 'Data', config: {} },
          { id: 'qd', type: 'docker_service', title: 'Qdrant', config: {} },
        ],
        edges: [{ id: 'e', source: 'st', source_port: 'folder', target: 'qd', target_port: 'data', kind: 'data', back: false }],
      } as unknown as Workflow,
    })
  beforeEach(() => {
    wired()
    useRun.setState({ status: 'running' })
    useToasts.setState({ items: [] })
    vi.spyOn(client.api, 'storageVolume').mockResolvedValue({ bytes: 5 * MB, cap_bytes: 10 * MB, used_by: 'Qdrant' })
    vi.spyOn(client.api, 'deleteStorageVolume').mockResolvedValue(undefined)
  })

  it('shows Used by, the size of the cap, and no file list or All files', async () => {
    render(<StorageBody nodeId="st" managed />)
    expect(await screen.findByText('Used by Qdrant')).toBeInTheDocument()
    expect(screen.getByText('5 MB of 10 MB')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'All files' })).toBeNull()
    expect(client.listStorage).not.toHaveBeenCalled()
  })

  it('says Over its cap with storage-over when the size passes the cap', async () => {
    vi.mocked(client.api.storageVolume).mockResolvedValue({ bytes: 12 * MB, cap_bytes: 10 * MB, used_by: 'Qdrant' })
    render(<StorageBody nodeId="st" managed />)
    const over = await screen.findByText('Over its cap')
    expect(over).toHaveClass('storage-over')
  })

  it('before the first run: Used by the node title, No data yet, no Delete data', async () => {
    vi.mocked(client.api.storageVolume).mockRejectedValue(new client.ApiError(404, 'no volume'))
    render(<StorageBody nodeId="st" managed />)
    expect(await screen.findByText('Used by Qdrant')).toBeInTheDocument()
    expect(screen.getByText('No data yet')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Delete data' })).toBeNull()
  })

  it('refreshes the size when the run ends', async () => {
    render(<StorageBody nodeId="st" managed />)
    await screen.findByText('Used by Qdrant')
    act(() => useRun.setState({ status: 'completed' }))
    await waitFor(() => expect(client.api.storageVolume).toHaveBeenCalledTimes(2))
  })

  it('Delete data asks with the size and deletes only on yes', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
    render(<StorageBody nodeId="st" managed />)
    const btn = await screen.findByRole('button', { name: 'Delete data' })
    await userEvent.click(btn)
    expect(confirm).toHaveBeenCalledWith('Delete the data of this Storage (5 MB)? It cannot be undone.')
    expect(client.api.deleteStorageVolume).not.toHaveBeenCalled()
    await userEvent.click(btn)
    await waitFor(() => expect(client.api.deleteStorageVolume).toHaveBeenCalledWith('wf', 'st'))
    expect(await screen.findByText('No data yet')).toBeInTheDocument()
  })

  it('a 409 toasts that the run and the operator must stop first', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    vi.mocked(client.api.deleteStorageVolume).mockRejectedValue(new client.ApiError(409, 'live'))
    render(<StorageBody nodeId="st" managed />)
    await userEvent.click(await screen.findByRole('button', { name: 'Delete data' }))
    await waitFor(() => expect(useToasts.getState().items.map((t) => t.text)).toContain('Stop the run and the operator first'))
  })

  it('a folder Storage wired into Docker keeps its file list', async () => {
    vi.mocked(client.listStorage).mockResolvedValue(listing([file('a.bin', 'other')]))
    render(<StorageBody nodeId="st" managed={false} />)
    expect(await screen.findByText('a.bin')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'All files' })).toBeInTheDocument()
    expect(client.api.storageVolume).not.toHaveBeenCalled()
  })

  it('a Storage not wired into a Docker service and holding no container data lists files', async () => {
    useWorkflow.setState({ workflow: { slug: 'wf', nodes: [], edges: [] } as unknown as Workflow })
    vi.mocked(client.api.storageVolume).mockRejectedValue(new client.ApiError(404, 'no volume'))
    vi.mocked(client.listStorage).mockResolvedValue(listing([file('a.bin', 'other')]))
    render(<StorageBody nodeId="st" managed />)
    expect(await screen.findByText('a.bin')).toBeInTheDocument()
  })

  it('a Storage unwired from Docker that still holds its data shows it, with Delete data, then its files', async () => {
    useWorkflow.setState({ workflow: { slug: 'wf', nodes: [], edges: [] } as unknown as Workflow })
    vi.mocked(client.api.storageVolume).mockResolvedValue({ bytes: 5 * MB, cap_bytes: 10 * MB, used_by: null })
    vi.mocked(client.listStorage).mockResolvedValue(listing([]))
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    render(<StorageBody nodeId="st" managed />)
    expect(await screen.findByText('Not used by a Docker service')).toBeInTheDocument()
    expect(screen.getByText('5 MB of 10 MB')).toBeInTheDocument()
    expect(client.listStorage).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: 'Delete data' }))
    await waitFor(() => expect(client.api.deleteStorageVolume).toHaveBeenCalledWith('wf', 'st'))
    expect(await screen.findByRole('button', { name: 'All files' })).toBeInTheDocument()
  })

  it('measures again every minute while the run is live, and not after it ends', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      render(<StorageBody nodeId="st" managed />)
      await screen.findByText('Used by Qdrant', {}, SLOW)
      expect(client.api.storageVolume).toHaveBeenCalledTimes(1)
      await act(() => vi.advanceTimersByTimeAsync(60_000))
      expect(client.api.storageVolume).toHaveBeenCalledTimes(2)
      act(() => useRun.setState({ status: 'serving' }))  // a status change measures at once, and the timer goes on
      await waitFor(() => expect(client.api.storageVolume).toHaveBeenCalledTimes(3), SLOW)
      await act(() => vi.advanceTimersByTimeAsync(60_000))
      expect(client.api.storageVolume).toHaveBeenCalledTimes(4)
      act(() => useRun.setState({ status: 'completed' }))
      await waitFor(() => expect(client.api.storageVolume).toHaveBeenCalledTimes(5), SLOW)
      await act(() => vi.advanceTimersByTimeAsync(180_000))
      expect(client.api.storageVolume).toHaveBeenCalledTimes(5)
    } finally {
      vi.useRealTimers()
    }
  })

  it('shows Over its cap once a live measure passes it', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      render(<StorageBody nodeId="st" managed />)
      await screen.findByText('5 MB of 10 MB', {}, SLOW)
      vi.mocked(client.api.storageVolume).mockResolvedValue({ bytes: 12 * MB, cap_bytes: 10 * MB, used_by: 'Qdrant' })
      await act(() => vi.advanceTimersByTimeAsync(60_000))
      expect(await screen.findByText('Over its cap', {}, SLOW)).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })
})
