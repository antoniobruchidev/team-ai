import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useEffect } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { DevicesTab, page } from '../components/settings/DevicesTab'
import DeviceWaiting from '../components/DeviceWaiting'
import { ConnectPhone } from '../components/settings/ConnectPhone'
import { useDevice } from '../store/device'
import { useShell } from '../store/shell'

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

const dev = (o: Record<string, unknown>) => ({
  id: 'd1', name: 'Phone', status: 'allowed', first_seen: 1700000000, last_seen: 1700000600,
  user_agent: 'UA', tailscale_login: null, returned_after_silence: false, ip: '192.0.2.5', ...o,
})

let fetchMock: ReturnType<typeof vi.fn>
beforeEach(() => {
  fetchMock = vi.fn()
  useDevice.setState({ refusal: null })
  useShell.setState({ unlock: null })
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('DeviceWaiting', () => {
  it('waits for the owner and polls /api/workflows every 5 s, reloading once it succeeds', async () => {
    vi.useFakeTimers()
    const reload = vi.fn()
    fetchMock
      .mockResolvedValueOnce(json({ detail: { error: 'device_pending' } }, 403))
      .mockResolvedValueOnce(json([]))
    render(<DeviceWaiting reason="device_pending" onAllowed={reload} />)
    expect(screen.getByText('Waiting for the owner')).toBeTruthy()
    expect(screen.getByText('Allow this device in Settings → Devices on this machine or another allowed device.')).toBeTruthy()
    await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[0][0]).toBe('/api/workflows')
    expect(reload).not.toHaveBeenCalled()
    await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it('says a denied device was denied and does not poll', async () => {
    vi.useFakeTimers()
    render(<DeviceWaiting reason="device_denied" onAllowed={vi.fn()} />)
    expect(screen.getByText('This device was denied.')).toBeTruthy()
    await act(async () => { await vi.advanceTimersByTimeAsync(20000) })
    expect(fetchMock).not.toHaveBeenCalled()
  })
})

describe('DevicesTab', () => {
  it('lists pending first with name field, Allow and Deny; allowed after with last seen and Forget', async () => {
    fetchMock.mockResolvedValue(json([
      dev({ id: 'a', name: 'Laptop', returned_after_silence: true }),
      dev({ id: 'p', name: 'Pixel', status: 'pending', last_seen: 1700000900 }),
    ]))
    render(<DevicesTab />)
    await screen.findByText('Laptop')
    const rows = screen.getAllByTestId('device-row')
    expect(rows[0].getAttribute('data-status')).toBe('pending')
    expect(within(rows[0]).getByLabelText('Device name')).toBeTruthy()
    expect(within(rows[0]).getByRole('button', { name: 'Allow' })).toBeTruthy()
    expect(within(rows[0]).getByRole('button', { name: 'Deny' })).toBeTruthy()
    expect(within(rows[1]).getByText('Laptop')).toBeTruthy()
    expect(within(rows[1]).getByText(/last seen/i)).toBeTruthy()
    expect(within(rows[1]).getByText(/returned after silence/)).toBeTruthy()
    expect(within(rows[1]).getByRole('button', { name: 'Forget' })).toBeTruthy()
  })

  it('Allow sends the typed name', async () => {
    fetchMock.mockImplementation(async (_url: string, init?: RequestInit) => {
      if (init?.method === 'POST') return json(dev({ id: 'p', name: 'My Pixel' }))
      return json([dev({ id: 'p', name: 'Pixel', status: 'pending' })])
    })
    render(<DevicesTab />)
    const input = await screen.findByLabelText('Device name')
    await userEvent.clear(input)
    await userEvent.type(input, 'My Pixel')
    await userEvent.click(screen.getByRole('button', { name: 'Allow' }))
    await waitFor(() => {
      const call = fetchMock.mock.calls.find((c) => c[1]?.method === 'POST')!
      expect(call[0]).toBe('/api/devices/p/allow')
      expect(JSON.parse(call[1].body)).toEqual({ name: 'My Pixel' })
    })
  })

  it('Rotate phone token asks first, then shows the new token once with a copy button', async () => {
    fetchMock.mockImplementation(async (url: string) => {
      if (url === '/api/devices/rotate') return json({ remote_token: 'tok-new-123' })
      return json([])
    })
    render(<DevicesTab />)
    await userEvent.click(await screen.findByRole('button', { name: 'Rotate phone token' }))
    expect(fetchMock.mock.calls.some((c) => c[0] === '/api/devices/rotate')).toBe(false)
    await userEvent.click(screen.getByRole('button', { name: 'Rotate' }))
    expect(await screen.findByText('tok-new-123')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Copy' })).toBeTruthy()
  })

  it('Sign out all browsers asks first, then opens the page again', async () => {
    const reload = vi.spyOn(page, 'reload').mockImplementation(() => {})
    fetchMock.mockImplementation(async (url: string) =>
      url === '/api/devices/sign-out-browsers' ? new Response(null, { status: 204 }) : json([]))
    const sent = () => fetchMock.mock.calls.filter((c) => c[0] === '/api/devices/sign-out-browsers')
    render(<DevicesTab />)
    await userEvent.click(await screen.findByRole('button', { name: 'Sign out all browsers' }))
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await userEvent.click(screen.getByRole('button', { name: 'Sign out all browsers' }))
    expect(sent()).toHaveLength(0)
    await userEvent.click(screen.getByRole('button', { name: 'Sign out' }))
    await waitFor(() => expect(reload).toHaveBeenCalledOnce())
    expect(sent()).toHaveLength(1)
  })

  it('Sign out all browsers from a locked device brings the password field into view, then signs out', async () => {
    const reload = vi.spyOn(page, 'reload').mockImplementation(() => {})
    const shown: Element[] = []
    Element.prototype.scrollIntoView = function () { shown.push(this) }
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === '/api/shell/unlock') return json({ unlock: 'tok-1' })
      if (url !== '/api/devices/sign-out-browsers') return json([])
      const unlocked = (init?.headers as Record<string, string> | undefined)?.['X-Shell-Unlock'] === 'tok-1'
      return unlocked ? new Response(null, { status: 204 }) : json({ detail: { error: 'shell_locked' } }, 403)
    })
    render(<DevicesTab />)
    await userEvent.click(await screen.findByRole('button', { name: 'Sign out all browsers' }))
    await userEvent.click(screen.getByRole('button', { name: 'Sign out' }))
    const field = await screen.findByLabelText('Shell password')
    expect(document.activeElement).toBe(field)
    expect(shown.some((el) => el.contains(field))).toBe(true)
    await userEvent.type(field, 'correct horse')
    await userEvent.click(screen.getByRole('button', { name: 'Unlock' }))
    await waitFor(() => expect(reload).toHaveBeenCalledOnce())
  })

  it('Allow refused with shell_locked asks for the shell password, then retries with the unlock', async () => {
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === '/api/shell/unlock') return json({ unlock: 'tok-1' })
      const unlocked = (init?.headers as Record<string, string> | undefined)?.['X-Shell-Unlock'] === 'tok-1'
      if (init?.method === 'POST') return unlocked ? json(dev({ id: 'p' })) : json({ detail: { error: 'shell_locked' } }, 403)
      return json([dev({ id: 'p', status: 'pending' })])
    })
    render(<DevicesTab />)
    await userEvent.click(await screen.findByRole('button', { name: 'Allow' }))
    await userEvent.type(await screen.findByLabelText('Shell password'), 'correct horse')
    await userEvent.click(screen.getByRole('button', { name: 'Unlock' }))
    await waitFor(() => expect(fetchMock.mock.calls.filter((c) => c[0] === '/api/devices/p/allow')).toHaveLength(2))
    await waitFor(() => expect(screen.queryByLabelText('Shell password')).toBeNull())
    expect(useShell.getState().unlock).toBe('tok-1')
  })

  it('Clear lockout on an allowed device posts clear-lockout', async () => {
    fetchMock.mockImplementation(async (_u: string, init?: RequestInit) =>
      init?.method === 'POST' ? json({ cleared: 'a' }) : json([dev({ id: 'a', name: 'Laptop' })]),
    )
    render(<DevicesTab />)
    await userEvent.click(await screen.findByRole('button', { name: 'Clear lockout' }))
    await waitFor(() => expect(fetchMock.mock.calls.some((c) => c[0] === '/api/devices/a/clear-lockout' && c[1]?.method === 'POST')).toBe(true))
    expect(await screen.findByText('Lockout cleared.')).toBeTruthy()
  })
  it('Deny, Forget and Cancel on the Rotate confirm', async () => {
    fetchMock.mockImplementation(async (_u: string, init?: RequestInit) =>
      init?.method !== 'GET' ? json({}) : json([
        dev({ id: 'p', status: 'pending' }),
        dev({ id: 'a', name: 'Laptop' }),
      ]),
    )
    render(<DevicesTab />)
    await userEvent.click(await screen.findByRole('button', { name: 'Deny' }))
    await waitFor(() => expect(fetchMock.mock.calls.some((c) => c[0] === '/api/devices/p/deny' && c[1]?.method === 'POST')).toBe(true))
    await userEvent.click(await screen.findByRole('button', { name: 'Forget' }))
    await waitFor(() => expect(fetchMock.mock.calls.some((c) => c[0] === '/api/devices/a' && c[1]?.method === 'DELETE')).toBe(true))
    await userEvent.click(screen.getByRole('button', { name: 'Rotate phone token' }))
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.getByRole('button', { name: 'Rotate phone token' })).toBeTruthy()
    expect(fetchMock.mock.calls.some((c) => c[0] === '/api/devices/rotate')).toBe(false)
  })

  it('clears an earlier error after a later successful load', async () => {
    let fail = true
    fetchMock.mockImplementation(async (_u: string, init?: RequestInit) => {
      if (init?.method === 'POST') {
        if (fail) { fail = false; return json({ detail: 'boom' }, 500) }
        return json({})
      }
      return json([dev({ id: 'p', status: 'pending' })])
    })
    render(<DevicesTab />)
    await userEvent.click(await screen.findByRole('button', { name: 'Deny' }))
    expect(await screen.findByRole('alert')).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: 'Deny' }))
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull())
  })
})

describe('ConnectPhone', () => {
  it('shows a QR code, the link and the one-use note', async () => {
    fetchMock.mockResolvedValue(json({ code: 'c1', url: 'https://example.ts.net/login?token=t&pair=c1' }))
    const { container } = render(<ConnectPhone />)
    await userEvent.click(screen.getByRole('button', { name: 'Connect phone' }))
    expect(await screen.findByText('https://example.ts.net/login?token=t&pair=c1')).toBeTruthy()
    expect(container.querySelector('svg, img')).toBeTruthy()
    expect(screen.getByText('Works once, for 10 minutes.')).toBeTruthy()
    const call = fetchMock.mock.calls[0]
    expect(call[0]).toBe('/api/devices/pair-code')
  })

  it('a refused base (a malformed HARNESS_PUBLIC_URL) shows the reason and the address field', async () => {
    fetchMock.mockResolvedValue(json({ detail: 'HARNESS_PUBLIC_URL in .env must be a full address' }, 400))
    render(<ConnectPhone />)
    await userEvent.click(screen.getByRole('button', { name: 'Connect phone' }))
    expect(await screen.findByText(/HARNESS_PUBLIC_URL in .env must be a full address/)).toBeTruthy()
    expect(screen.getByLabelText('Address the phone reaches TeamAI at')).toBeTruthy()
  })

  it('a loopback link draws no QR code and asks for the address', async () => {
    fetchMock.mockImplementation(async (_url: string, init?: RequestInit) => {
      const body = JSON.parse(String(init?.body ?? '{}'))
      return body.typed
        ? json({ code: 'c2', url: `${body.base}/login?token=t&pair=c2`, loopback: false, public_url: null })
        : json({ code: 'c1', url: 'http://localhost:7441/login?token=t&pair=c1', loopback: true, public_url: null })
    })
    const { container } = render(<ConnectPhone />)
    await userEvent.click(screen.getByRole('button', { name: 'Connect phone' }))
    const field = await screen.findByLabelText('Address the phone reaches TeamAI at')
    expect(screen.getByText('Set HARNESS_PUBLIC_URL in .env to your Tailscale address, or type it here.')).toBeTruthy()
    expect(container.querySelector('svg, img')).toBeNull()
    expect(screen.queryByText(/localhost:7441\/login/)).toBeNull()
    await userEvent.type(field, 'https://box.example.ts.net')
    await userEvent.click(screen.getByRole('button', { name: 'Make link' }))
    expect(await screen.findByText('https://box.example.ts.net/login?token=t&pair=c2')).toBeTruthy()
    expect(container.querySelector('svg, img')).toBeTruthy()
    expect(JSON.parse(String(fetchMock.mock.calls[1][1].body))).toEqual({ base: 'https://box.example.ts.net', typed: true })
  })

  it('the field is prefilled from the public url the backend reports', async () => {
    fetchMock.mockResolvedValue(json({ code: 'c1', url: 'http://localhost:7440/login?token=t&pair=c1', loopback: true, public_url: 'http://127.0.0.1:7440' }))
    render(<ConnectPhone />)
    await userEvent.click(screen.getByRole('button', { name: 'Connect phone' }))
    expect(((await screen.findByLabelText('Address the phone reaches TeamAI at')) as HTMLInputElement).value).toBe('http://127.0.0.1:7440')
  })

  it('with a public url the QR link uses it', async () => {
    fetchMock.mockResolvedValue(json({ code: 'c1', url: 'https://box.example.ts.net/login?token=t&pair=c1', loopback: false, public_url: 'https://box.example.ts.net' }))
    const { container } = render(<ConnectPhone />)
    await userEvent.click(screen.getByRole('button', { name: 'Connect phone' }))
    expect(await screen.findByText('https://box.example.ts.net/login?token=t&pair=c1')).toBeTruthy()
    expect(container.querySelector('svg, img')).toBeTruthy()
    expect(screen.queryByLabelText('Address the phone reaches TeamAI at')).toBeNull()
  })

  it('shell_locked asks for the shell password, then makes the link', async () => {
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === '/api/shell/unlock') return json({ unlock: 'tok-1' })
      const unlocked = (init?.headers as Record<string, string> | undefined)?.['X-Shell-Unlock'] === 'tok-1'
      return unlocked
        ? json({ code: 'c1', url: 'https://example.ts.net/login?token=t&pair=c1' })
        : json({ detail: { error: 'shell_locked' } }, 403)
    })
    render(<ConnectPhone />)
    await userEvent.click(screen.getByRole('button', { name: 'Connect phone' }))
    await userEvent.type(await screen.findByLabelText('Shell password'), 'correct horse')
    await userEvent.click(screen.getByRole('button', { name: 'Unlock' }))
    expect(await screen.findByText('https://example.ts.net/login?token=t&pair=c1')).toBeTruthy()
    expect(screen.queryByLabelText('Shell password')).toBeNull()
  })
})

// ---- App start-up and refusals while open
vi.mock('../components/Canvas', () => ({ default: () => <div data-testid="canvas" /> }))
function Probe({ path }: { path: string }) {
  useEffect(() => { void fetch(path) }, [path])
  return null
}
vi.mock('../components/TopBar', () => ({ default: () => <Probe path="/api/probe-topbar" /> }))
vi.mock('../components/Library', () => ({ default: () => <Probe path="/api/probe-library" /> }))
vi.mock('../components/Inspector', () => ({ default: () => null }))
vi.mock('../components/RunPanel', () => ({ default: () => null }))
vi.mock('../components/Toasts', () => ({ default: () => null }))
vi.mock('../components/LimitBanner', () => ({ default: () => <div>limit banner</div> }))
vi.mock('../components/Attribution', () => ({ default: () => null }))
vi.mock('../components/HumanInputDialog', () => ({ default: () => null }))
vi.mock('../components/WriteApprovalDialog', () => ({ default: () => null }))
vi.mock('../components/DisplayWindow', () => ({ default: () => null }))
vi.mock('../components/storage/LeftoverStorage', () => ({ LeftoverStorageHost: () => null }))
vi.mock('../components/TerminalPane', () => ({ default: () => null }))
vi.mock('../components/phone/PhoneView', () => ({ default: () => null }))

class FakeSocket {
  static instances: FakeSocket[] = []
  static OPEN = 1
  readyState = 0
  onopen: (() => void) | null = null
  onmessage: ((m: unknown) => void) | null = null
  onclose: ((e: { code: number }) => void) | null = null
  url: string
  constructor(url: string) { this.url = url; FakeSocket.instances.push(this) }
  send() {}
  close() {}
}
const wfBody = { workflow: { version: 1, name: 'W', slug: 'w', nodes: [], edges: [], settings: {}, revision: 1 }, issues: [] }

describe('App start-up', () => {
  beforeEach(() => {
    FakeSocket.instances = []
    vi.stubGlobal('WebSocket', FakeSocket)
    window.history.replaceState(null, '', '/?workflow=w')
  })

  it('has one API request in flight and no socket until the first answer arrives', async () => {
    const { default: App } = await import('../App')
    let release!: (r: Response) => void
    const pending = new Promise<Response>((r) => { release = r })
    fetchMock.mockImplementation((url: string) =>
      url === '/api/nodes' ? pending : Promise.resolve(json(url === '/api/workflows/w' ? wfBody : [])),
    )
    render(<App />)
    await act(async () => { await Promise.resolve() })
    expect(fetchMock.mock.calls.map((c) => c[0])).toEqual(['/api/nodes'])
    expect(FakeSocket.instances).toHaveLength(0)
    await act(async () => { release(json([])) })
    await waitFor(() => expect(fetchMock.mock.calls.some((c) => c[0] === '/api/probe-topbar')).toBe(true))
    await waitFor(() => expect(FakeSocket.instances.length).toBeGreaterThan(0))
  })

  it('shows the waiting page when the first request is refused as device_pending', async () => {
    const { default: App } = await import('../App')
    fetchMock.mockResolvedValue(json({ detail: { error: 'device_pending' } }, 403))
    render(<App />)
    expect(await screen.findByText('Waiting for the owner')).toBeTruthy()
    expect(fetchMock.mock.calls.some((c) => c[0] === '/api/probe-topbar')).toBe(false)
  })

  it('shows the notice about the deleted Claude token above the canvas, in one column with the limit banner', async () => {
    const { default: App } = await import('../App')
    fetchMock.mockImplementation(async (url: string) =>
      json(url === '/api/codespaces/token-notice' ? { due: true } : url === '/api/workflows/w' ? wfBody : []))
    render(<App />)
    const notice = await screen.findByText(/no longer keeps a Claude token/)
    const column = notice.closest('.canvas-notices')
    expect(column).not.toBeNull()
    expect(column).toContainElement(screen.getByText('limit banner'))
  })

  it('an API 403 device_denied after start-up shows the denied page', async () => {
    const { default: App } = await import('../App')
    fetchMock.mockImplementation(async (url: string) => json(url === '/api/workflows/w' ? wfBody : []))
    render(<App />)
    await waitFor(() => expect(FakeSocket.instances.length).toBeGreaterThan(0))
    const { api } = await import('../api/client')
    fetchMock.mockResolvedValue(json({ detail: { error: 'device_denied' } }, 403))
    await act(async () => { await api.nodes().catch(() => {}) })
    expect(await screen.findByText('This device was denied.')).toBeTruthy()
  })

  it('a socket closed with 4410 shows the waiting page and does not reconnect', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const { default: App } = await import('../App')
    fetchMock.mockImplementation(async (url: string) => json(url === '/api/workflows/w' ? wfBody : []))
    render(<App />)
    await vi.waitFor(() => expect(FakeSocket.instances.length).toBeGreaterThan(0))
    const before = FakeSocket.instances.length
    await act(async () => { FakeSocket.instances.forEach((s) => s.onclose?.({ code: 4410 })) })
    expect(await screen.findByText('Waiting for the owner')).toBeTruthy()
    await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
    expect(FakeSocket.instances.length).toBe(before)
  })
})
