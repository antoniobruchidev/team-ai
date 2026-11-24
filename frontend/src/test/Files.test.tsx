import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const phone = vi.hoisted(() => ({ phone: false }))
vi.mock('../components/phone/usePhone', () => ({ usePhone: () => phone }))
vi.mock('../components/settings/SettingsWindow', () => ({ SettingsWindow: () => null }))
vi.mock('../components/Proposals', () => ({ default: () => null }))
vi.mock('../components/Tickets', () => ({ default: () => null }))
vi.mock('../components/SandboxNotice', () => ({ default: () => null }))
vi.mock('../components/WorkflowPicker', () => ({ default: () => null }))

import TopBar from '../components/TopBar'
import { useHanded, type HandedFile } from '../store/handed'
import { useWorkflow } from '../store/workflow'

class FakeSocket {
  static instances: FakeSocket[] = []
  static OPEN = 1
  readyState = 1
  onopen: (() => void) | null = null
  onmessage: ((m: { data: unknown }) => void) | null = null
  onclose: (() => void) | null = null
  send = vi.fn()
  close = vi.fn()
  url: string
  constructor(url: string) {
    this.url = url
    FakeSocket.instances.push(this)
  }
}

const file = (id: string, kind: HandedFile['kind'], at = 100): HandedFile => ({
  id,
  title: `Title ${id}`,
  path: `/work/${id}`,
  kind,
  size: 10,
  handed_at: at,
})

let list: HandedFile[]
let bodies: Record<string, string>
let fetchMock: ReturnType<typeof vi.fn>

beforeEach(() => {
  phone.phone = false
  FakeSocket.instances = []
  vi.stubGlobal('WebSocket', FakeSocket)
  list = []
  bodies = {}
  fetchMock = vi.fn(async (url: string, init?: { method?: string }) => {
    const method = init?.method ?? 'GET'
    if (method === 'DELETE') return new Response(null, { status: 204 })
    if (url.endsWith('/files')) return new Response(JSON.stringify(list), { status: 200 })
    const id = decodeURIComponent(url.split('/files/')[1])
    return new Response(bodies[id] ?? '', { status: 200 })
  })
  vi.stubGlobal('fetch', fetchMock)
  useHanded.setState({ files: [], open: [] })
  useWorkflow.setState({ workflow: { slug: 'wf', name: 'WF', nodes: [] } as never })
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const setup = async (files: HandedFile[] = []) => {
  list = files
  render(<TopBar />)
  await waitFor(() => expect(useHanded.getState().files).toEqual(files))
}
const openList = () => userEvent.click(screen.getByRole('button', { name: /^Files/ }))

describe('Files', () => {
  it('sits immediately before Settings, with a count badge only when there are files', async () => {
    await setup([file('a', 'md'), file('b', 'text')])
    const btn = screen.getByRole('button', { name: /^Files/ })
    expect(btn.parentElement?.nextElementSibling).toBe(screen.getByRole('button', { name: 'Settings' }))
    expect(btn).toHaveTextContent('2')
    cleanup()
    useHanded.setState({ files: [], open: [] })
    await setup([])
    expect(screen.getByRole('button', { name: /^Files/ })).toHaveTextContent(/^Files$/)
  })

  it('lists title, path and kind, newest first, and says when empty', async () => {
    await setup([file('new', 'md', 200), file('old', 'html', 100)])
    await openList()
    const items = screen.getAllByRole('menuitem')
    expect(items[0]).toHaveTextContent('Title new')
    expect(items[0]).toHaveTextContent('/work/new')
    expect(items[0]).toHaveTextContent('md')
    expect(items[1]).toHaveTextContent('Title old')
    cleanup()
    useHanded.setState({ files: [], open: [] })
    await setup([])
    await openList()
    expect(screen.getByText('Nothing handed to you yet.')).toBeInTheDocument()
  })

  it('opens a window from the list; _ keeps the file, x removes it', async () => {
    bodies.a = '# Hello'
    await setup([file('a', 'md')])
    await openList()
    await userEvent.click(screen.getByRole('menuitem', { name: /Title a/ }))
    expect(screen.queryByRole('menu')).toBeNull()
    const win = screen.getByRole('dialog', { name: 'Title a' })
    expect(win).toHaveTextContent('/work/a')
    expect(await screen.findByRole('heading', { name: 'Hello' })).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: '_' }))
    expect(screen.queryByRole('dialog', { name: 'Title a' })).toBeNull()
    expect(useHanded.getState().files).toHaveLength(1)

    await openList()
    await userEvent.click(screen.getByRole('menuitem', { name: /Title a/ }))
    expect(screen.getByTitle('Back to Files')).toBeInTheDocument()
    await userEvent.click(screen.getByTitle('Remove from Files'))
    expect(fetchMock).toHaveBeenCalledWith('/api/workflows/wf/files/a', expect.objectContaining({ method: 'DELETE' }))
    await waitFor(() => expect(useHanded.getState().files).toEqual([]))
    expect(screen.queryByRole('dialog', { name: 'Title a' })).toBeNull()
  })

  it('says so and keeps the file when the remove fails', async () => {
    bodies.a = 'x'
    await setup([file('a', 'text')])
    fetchMock.mockImplementation(async (_url: string, init?: { method?: string }) =>
      init?.method === 'DELETE' ? new Response('boom', { status: 500 }) : new Response('x', { status: 200 }),
    )
    act(() => useHanded.getState().openFile('a'))
    await userEvent.click(await screen.findByTitle('Remove from Files'))
    expect(await screen.findByText('Could not remove this file.')).toBeInTheDocument()
    expect(screen.getByRole('dialog', { name: 'Title a' })).toBeInTheDocument()
    expect(useHanded.getState().files).toHaveLength(1)
  })

  it('a file_handed message adds the file on top and opens its window', async () => {
    bodies.n = 'plain'
    await setup([file('a', 'md')])
    const sock = FakeSocket.instances[0]
    expect(sock.url).toContain('/ws/workflows/wf')
    act(() => sock.onmessage?.({ data: JSON.stringify({ type: 'file_handed', file: file('n', 'text', 300) }) }))
    expect(useHanded.getState().files.map((f) => f.id)).toEqual(['n', 'a'])
    expect(await screen.findByRole('dialog', { name: 'Title n' })).toBeInTheDocument()
  })

  it('renders each kind', async () => {
    bodies = { m: '**bold**', t: 'raw <b>text</b>', h: '<p>page</p>' }
    await setup([file('m', 'md'), file('t', 'text'), file('i', 'image'), file('h', 'html')])
    act(() => ['m', 't', 'i', 'h'].forEach((id) => useHanded.getState().openFile(id)))
    const md = await screen.findByRole('dialog', { name: 'Title m' })
    await waitFor(() => expect(md.querySelector('.md strong')).not.toBeNull())
    const t = screen.getByRole('dialog', { name: 'Title t' })
    await waitFor(() => expect(t.querySelector('pre')?.textContent).toBe('raw <b>text</b>'))
    const img = screen.getByRole('dialog', { name: 'Title i' }).querySelector('img')
    expect(img?.getAttribute('src')).toBe('/api/workflows/wf/files/i')
    const h = screen.getByRole('dialog', { name: 'Title h' })
    await waitFor(() => expect(h.querySelector('iframe')?.getAttribute('srcdoc')).toContain('<p>page</p>'))
  })

  it('has no Files button in the phone view', async () => {
    phone.phone = true
    render(<TopBar />)
    expect(screen.queryByRole('button', { name: /^Files/ })).toBeNull()
  })
})
