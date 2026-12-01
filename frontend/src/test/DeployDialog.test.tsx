import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { DeployDialog, KEY_HINT } from '../components/settings/DeployDialog'

const KEY_A = 'sk-paste-AAAA-1111'
const KEY_B = 'sk-paste-BBBB-2222'
const BUILDS = [
  { slug: 'flow', version: 1, revision: 3, built_at: 1, size: 10, manifest: {} },
  { slug: 'flow', version: 2, revision: 4, built_at: 2, size: 10, manifest: {} },
  { slug: 'other', version: 1, revision: 1, built_at: 1, size: 10, manifest: {} },
]
type Preview = { summary: string; keys_needed: string[]; agent_providers: string[]; agent_models?: Record<string, string[]>; problems: string[] }
const PREVIEW: Preview = {
  summary: 'package: flow v2\nport: 7450',
  keys_needed: ['provider:openai', 'secret:TOKEN'],
  agent_providers: [],
  problems: [],
}

type Call = { url: string; method: string; body: string | null }
let calls: Call[] = []
let preview: (url: URL) => Preview = () => PREVIEW
let deployAnswer: () => Response = () => json(200, { id: 9, status: 'approved' })

function json(status: number, body: unknown) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

beforeEach(() => {
  calls = []
  preview = () => PREVIEW
  deployAnswer = () => json(200, { id: 9, status: 'approved' })
  localStorage.clear()
  sessionStorage.clear()
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: string, init?: RequestInit) => {
      const url = new URL(input, 'http://teamai.test')
      calls.push({ url: input, method: init?.method ?? 'GET', body: (init?.body as string | undefined) ?? null })
      if (url.pathname === '/api/packages') return json(200, BUILDS)
      if (url.pathname === '/api/deployer/preview') return json(200, preview(url))
      if (url.pathname === '/api/deployer/deploy') return deployAnswer()
      if (url.pathname === '/api/deployer/update') return json(200, { id: 10, status: 'approved' })
      if (url.pathname === '/api/models')
        return json(200, {
          providers: [],
          models: [
            { id: 'small-1', provider: 'anthropic', media: false },
            { id: 'gpt-x', provider: 'openai', media: false },
          ],
        })
      return json(404, { detail: 'not found' })
    }),
  )
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

const deployButton = () => screen.getByRole('button', { name: 'Deploy' })

async function open(props: Partial<Parameters<typeof DeployDialog>[0]> = {}) {
  const onDone = vi.fn()
  const onClose = vi.fn()
  render(<DeployDialog server="box" onDone={onDone} onClose={onClose} {...props} />)
  await screen.findByText('package: flow v2', { exact: false })
  return { onDone, onClose }
}

describe('DeployDialog', () => {
  it('lists a service key under "Service keys on <server>" with the service id as its label', async () => {
    preview = () => ({ ...PREVIEW, keys_needed: ['provider:x', 'local:site-qdrant'] })
    await open({ server: 'srv' })
    const group = within(screen.getByRole('group', { name: 'Service keys on srv' }))
    expect(group.getByLabelText('site-qdrant')).toHaveAttribute('type', 'password')
    expect(group.queryByLabelText('provider:x')).toBeNull()
    expect(screen.getByLabelText('provider:x')).toBeInTheDocument()
  })

  it("labels a service key with the service's address on that server when the server lists it", async () => {
    preview = () => ({ ...PREVIEW, keys_needed: ['local:site-qdrant'] })
    await open({ server: 'srv', services: [{ id: 'site-qdrant', address: '127.0.0.1:6343', takes_key: true, absent: false }] })
    const group = within(screen.getByRole('group', { name: 'Service keys on srv' }))
    expect(group.getByLabelText('site-qdrant at 127.0.0.1:6343')).toHaveAttribute('type', 'password')
  })

  it('previews the newest version of a package and asks for one key field per needed key', async () => {
    await open()
    expect(screen.getByLabelText('Package')).toHaveValue('flow')
    expect(screen.getByLabelText('Version')).toHaveValue('2')
    expect(calls.some((c) => c.url.includes('/api/deployer/preview?server=box&slug=flow&version=2'))).toBe(true)
    const a = screen.getByLabelText('provider:openai')
    const b = screen.getByLabelText('secret:TOKEN')
    expect(a).toHaveAttribute('type', 'password')
    expect(b).toHaveAttribute('type', 'password')
    expect(screen.getAllByText(KEY_HINT)).toHaveLength(2)
    expect(screen.getByLabelText("Also listen on the server's tailnet address")).not.toBeChecked()
    expect(deployButton()).toBeDisabled()
    await userEvent.type(a, KEY_A)
    expect(deployButton()).toBeDisabled()
    await userEvent.type(b, KEY_B)
    expect(deployButton()).toBeEnabled()
    await userEvent.click(screen.getAllByRole('button', { name: 'Show' })[0])
    expect(a).toHaveAttribute('type', 'text')
  })

  it('lists the preview problems and keeps Deploy disabled', async () => {
    preview = () => ({ summary: '', keys_needed: [], agent_providers: [], problems: ['box: TeamAI address not set', 'package flow v2: no such build'] })
    render(<DeployDialog server="box" onDone={vi.fn()} onClose={vi.fn()} />)
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('box: TeamAI address not set')
    expect(alert).toHaveTextContent('package flow v2: no such build')
    expect(deployButton()).toBeDisabled()
  })

  it('asks for the agents provider and model when the package has agents, then that provider key', async () => {
    preview = (url) => {
      const chosen = url.searchParams.get('agents_provider')
      return {
        summary: 'package: flow v2',
        keys_needed: chosen ? [`provider:${chosen}`] : [],
        agent_providers: ['anthropic', 'openai'],
        agent_models: { anthropic: ['small-1', 'big-2'], openai: ['gpt-x'] },
        problems: [],
      }
    }
    await open()
    expect(deployButton()).toBeDisabled() // no provider chosen yet
    await userEvent.selectOptions(screen.getByLabelText('Agents provider'), 'anthropic')
    const key = await screen.findByLabelText('provider:anthropic')
    expect(calls.some((c) => c.url.includes('agents_provider=anthropic'))).toBe(true)
    const options = [...(screen.getByLabelText('Agents model') as HTMLSelectElement).options].map((o) => o.value)
    expect(options).toEqual(['', 'small-1', 'big-2']) // only what the package ships for that provider
    await userEvent.selectOptions(screen.getByLabelText('Agents model'), 'small-1')
    await userEvent.type(key, KEY_A)
    await userEvent.click(deployButton())
    await waitFor(() => expect(calls.some((c) => c.url === '/api/deployer/deploy')).toBe(true))
    const sent = JSON.parse(calls.find((c) => c.url === '/api/deployer/deploy')!.body!)
    expect(sent.agents).toEqual({ provider: 'anthropic', model: 'small-1' })
    expect(sent.keys).toEqual({ 'provider:anthropic': KEY_A })
  })

  it('sends the keys only in the deploy body, then empties the fields', async () => {
    const log = vi.spyOn(console, 'log')
    const err = vi.spyOn(console, 'error')
    const warn = vi.spyOn(console, 'warn')
    const { onDone } = await open()
    await userEvent.click(screen.getByLabelText("Also listen on the server's tailnet address"))
    await userEvent.type(screen.getByLabelText('provider:openai'), KEY_A)
    await userEvent.type(screen.getByLabelText('secret:TOKEN'), KEY_B)
    await userEvent.click(deployButton())
    await waitFor(() => expect(onDone).toHaveBeenCalled())
    const deploy = calls.filter((c) => c.url === '/api/deployer/deploy')
    expect(deploy).toHaveLength(1)
    expect(JSON.parse(deploy[0].body!)).toEqual({
      server: 'box',
      slug: 'flow',
      version: 2,
      listen_tailnet: true,
      agents: null,
      keys: { 'provider:openai': KEY_A, 'secret:TOKEN': KEY_B },
    })
    for (const c of calls) {
      expect(c.url).not.toContain(KEY_A)
      expect(c.url).not.toContain(KEY_B)
      if (c !== deploy[0]) expect(c.body ?? '').not.toContain(KEY_A)
    }
    const stored = JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage })
    expect(stored).not.toContain(KEY_A)
    for (const spy of [log, err, warn]) expect(JSON.stringify(spy.mock.calls)).not.toContain(KEY_A)
    expect(screen.getByLabelText('provider:openai')).toHaveValue('')
    expect(screen.getByLabelText('secret:TOKEN')).toHaveValue('')
  })

  it('empties the key fields when the deploy is refused, and lists why', async () => {
    deployAnswer = () => json(422, { detail: { problems: ['key provider:openai is too short'] } })
    const { onDone } = await open()
    await userEvent.type(screen.getByLabelText('provider:openai'), KEY_A)
    await userEvent.type(screen.getByLabelText('secret:TOKEN'), KEY_B)
    await userEvent.click(deployButton())
    expect(await screen.findByText('key provider:openai is too short')).toBeInTheDocument()
    expect(screen.getByLabelText('provider:openai')).toHaveValue('')
    expect(screen.getByLabelText('secret:TOKEN')).toHaveValue('')
    expect(onDone).not.toHaveBeenCalled()
  })

  it('updates a deployed package to a fixed version with its own button', async () => {
    preview = () => ({ summary: 'update flow on box: v1 → v2', keys_needed: [], agent_providers: [], problems: [] })
    const onDone = vi.fn()
    render(<DeployDialog server="box" mode="update" slug="flow" version={2} onDone={onDone} onClose={vi.fn()} />)
    await screen.findByText('update flow on box: v1 → v2')
    expect(screen.queryByLabelText('Package')).toBeNull()
    expect(screen.queryByLabelText("Also listen on the server's tailnet address")).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Update to v2' }))
    await waitFor(() => expect(onDone).toHaveBeenCalled())
    const sent = calls.find((c) => c.url === '/api/deployer/update')!
    expect(JSON.parse(sent.body!)).toEqual({ server: 'box', slug: 'flow', version: 2, keys: {} })
  })

  it('drops a key that is no longer needed when the provider changes', async () => {
    preview = (url) => {
      const chosen = url.searchParams.get('agents_provider')
      return {
        summary: 'package: flow v2',
        keys_needed: chosen ? [`provider:${chosen}`] : [],
        agent_providers: ['anthropic', 'openai'],
        agent_models: { anthropic: [], openai: [] },
        problems: [],
      }
    }
    await open()
    await userEvent.selectOptions(screen.getByLabelText('Agents provider'), 'anthropic')
    await userEvent.type(await screen.findByLabelText('provider:anthropic'), KEY_A)
    await userEvent.selectOptions(screen.getByLabelText('Agents provider'), 'openai')
    await userEvent.type(await screen.findByLabelText('provider:openai'), KEY_B)
    await userEvent.click(deployButton())
    await waitFor(() => expect(calls.some((c) => c.url === '/api/deployer/deploy')).toBe(true))
    const body = calls.find((c) => c.url === '/api/deployer/deploy')!.body!
    expect(body).not.toContain(KEY_A)
    expect(JSON.parse(body).keys).toEqual({ 'provider:openai': KEY_B })
  })
})
