import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: {
      telegram: vi.fn().mockResolvedValue({ configured: false, paired: false, bot: null, chat: null, pairing_code: null, error: null }),
      github: vi.fn().mockResolvedValue({ configured: false, repo: null, auth: 'subscription', error: null }),
      routineStatus: vi.fn().mockResolvedValue({ configured: false }),
      codespaces: vi.fn().mockResolvedValue({}),
      packages: vi.fn(),
      models: vi.fn(),
    },
    deployOpsApi: {
      deployments: vi.fn(),
      preview: vi.fn(),
      deploy: vi.fn(),
      update: vi.fn(),
      push: vi.fn(),
      remove: vi.fn(),
      stop: vi.fn(),
      start: vi.fn(),
      runs: vi.fn(),
      run: vi.fn(),
      hookSecret: vi.fn(),
      size: vi.fn(),
      approve: vi.fn(),
      forget: vi.fn(),
    },
    deployerApi: {
      servers: vi.fn(),
      addServer: vi.fn(),
      setupScript: vi.fn(),
      scan: vi.fn(),
      confirm: vi.fn(),
      test: vi.fn(),
      setTeamaiUrl: vi.fn(),
      forget: vi.fn(),
      setupLocal: vi.fn(),
      listener: vi.fn(),
      setListener: vi.fn(),
    },
  }
})

import { ApiError, api, deployOpsApi, deployerApi } from '../api/client'
import { DeployedTab } from '../components/settings/DeployedTab'
import { SettingsWindow } from '../components/settings/SettingsWindow'

const FP = 'SHA256:AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcdefg'
const SCRIPT = '#!/bin/sh\nset -eu\necho prepare team-ai\n'
const BOX = { name: 'box', address: '192.0.2.10', port: 2222, state: 'connected', fingerprint: FP, teamai_url: null, helper: 1, created_at: 1763800000 }
const LOCAL = { name: 'local', state: 'new' }
const clipboard = { writeText: vi.fn(() => Promise.resolve()) }

beforeEach(() => {
  localStorage.clear()
  for (const f of Object.values(deployerApi)) vi.mocked(f).mockReset()
  clipboard.writeText.mockClear()
  Object.defineProperty(navigator, 'clipboard', { value: clipboard, configurable: true })
  vi.mocked(deployerApi.servers).mockResolvedValue([BOX, LOCAL] as never)
  vi.mocked(deployerApi.listener).mockResolvedValue({ enabled: false, port: null, running: false })
  vi.mocked(deployerApi.setupScript).mockResolvedValue(SCRIPT)
  for (const f of Object.values(deployOpsApi)) vi.mocked(f).mockReset()
  vi.mocked(deployOpsApi.deployments).mockResolvedValue([])
  vi.mocked(deployOpsApi.runs).mockResolvedValue({ runs: [] })
  vi.mocked(api.packages).mockResolvedValue([])
  vi.mocked(api.models).mockResolvedValue({ providers: [], models: [] })
})
afterEach(() => {
  cleanup()
  Object.defineProperty(navigator, 'clipboard', { value: clipboard, configurable: true })
  // @ts-expect-error jsdom has no execCommand; tests add one
  delete document.execCommand
})

const WEB = { name: 'web', address: 'server.example', port: 22, state: 'new' }

/** Renders the tab and walks the wizard to step 3 (or step 2 with `upTo: 2`). */
async function toStep(upTo: 2 | 3 = 3) {
  vi.mocked(deployerApi.addServer).mockResolvedValue(WEB as never)
  render(<DeployedTab />)
  await screen.findByRole('group', { name: 'Server box' })
  const wiz = within(screen.getByRole('region', { name: 'Add a server' }))
  await fillStep1()
  await userEvent.click(wiz.getByRole('button', { name: 'Add the server and continue' }))
  await wiz.findByText('echo prepare team-ai', { exact: false })
  if (upTo === 3) {
    await userEvent.click(wiz.getByRole('button', { name: 'I ran it — check the connection' }))
    await wiz.findByText('The server answered with this host key:')
  }
  return wiz
}

async function fillStep1(name = 'web', address = 'server.example', port = '22') {
  await userEvent.type(screen.getByLabelText('Server name'), name)
  await userEvent.type(screen.getByLabelText('Server address'), address)
  const p = screen.getByLabelText('SSH port')
  await userEvent.clear(p)
  await userEvent.type(p, port)
}

describe('DeployedTab', () => {
  it('is a tab after Packages', async () => {
    render(<SettingsWindow onClose={() => {}} />)
    const labels = screen.getAllByRole('tab').map((t) => t.textContent)
    expect(labels.indexOf('Deployed')).toBe(labels.indexOf('Packages') + 1)
    await userEvent.click(screen.getByRole('tab', { name: 'Deployed' }))
    expect(await screen.findByRole('group', { name: 'Server box' })).toBeInTheDocument()
  })

  it('lists a server with its login and actions, and This machine with its setup button', async () => {
    render(<DeployedTab />)
    const row = within(await screen.findByRole('group', { name: 'Server box' }))
    expect(row.getByText('team-ai@192.0.2.10:2222')).toBeInTheDocument()
    expect(row.getByText('connected')).toBeInTheDocument()
    for (const b of ['Test connection', 'Deploy…', 'Forget']) expect(row.getByRole('button', { name: b })).toBeInTheDocument()
    expect(row.queryByRole('button', { name: 'Continue setup' })).toBeNull()
    expect(row.getByLabelText("TeamAI's address for this server")).toBeInTheDocument()
    const local = within(screen.getByRole('group', { name: 'This machine' }))
    expect(local.getByRole('button', { name: 'Set up this machine' })).toBeInTheDocument()
  })

  it('puts IPv6 addresses in brackets', async () => {
    vi.mocked(deployerApi.servers).mockResolvedValue([{ ...BOX, address: '2001:db8::1', port: 22 }, LOCAL] as never)
    render(<DeployedTab />)
    const row = within(await screen.findByRole('group', { name: 'Server box' }))
    expect(row.getByText('team-ai@[2001:db8::1]:22')).toBeInTheDocument()
  })

  it.each([
    ['connected', 'connected'],
    ['new', 'setup not finished'],
    ['scanned', 'setup not finished'],
    ['host_key_changed', 'host key changed'],
    ['unreachable', 'unreachable'],
    ['setup_old', 'setup is out of date'],
  ])('shows state %s as "%s"', async (state, words) => {
    vi.mocked(deployerApi.servers).mockResolvedValue([{ ...BOX, state }, LOCAL] as never)
    render(<DeployedTab />)
    const row = within(await screen.findByRole('group', { name: 'Server box' }))
    expect(row.getByText(words)).toBeInTheDocument()
    if (state === 'connected' || state === 'unreachable') expect(row.queryByRole('button', { name: 'Continue setup' })).toBeNull()
    else expect(row.getByRole('button', { name: 'Continue setup' })).toBeInTheDocument()
  })

  it('forgets a server only after confirmation', async () => {
    vi.mocked(deployerApi.forget).mockResolvedValue(undefined)
    render(<DeployedTab />)
    const row = within(await screen.findByRole('group', { name: 'Server box' }))
    await userEvent.click(row.getByRole('button', { name: 'Forget' }))
    expect(deployerApi.forget).not.toHaveBeenCalled()
    await userEvent.click(row.getByRole('button', { name: 'Confirm forget' }))
    expect(deployerApi.forget).toHaveBeenCalledWith('box')
  })

  it('shows a refused forget verbatim in an alert', async () => {
    vi.mocked(deployerApi.forget).mockRejectedValue(new ApiError(409, 'box still has deployments: remove them first'))
    render(<DeployedTab />)
    const row = within(await screen.findByRole('group', { name: 'Server box' }))
    await userEvent.click(row.getByRole('button', { name: 'Forget' }))
    await userEvent.click(row.getByRole('button', { name: 'Confirm forget' }))
    expect(await row.findByRole('alert')).toHaveTextContent('box still has deployments: remove them first')
  })

  it("shows a failed test's error from the server in an alert", async () => {
    vi.mocked(deployerApi.test).mockResolvedValue({ ...BOX, state: 'unreachable', error: 'ssh: connect to host 192.0.2.10 port 2222: timed out' } as never)
    render(<DeployedTab />)
    const row = within(await screen.findByRole('group', { name: 'Server box' }))
    await userEvent.click(row.getByRole('button', { name: 'Test connection' }))
    expect(deployerApi.test).toHaveBeenCalledWith('box')
    expect(await row.findByRole('alert')).toHaveTextContent('ssh: connect to host 192.0.2.10 port 2222: timed out')
  })

  it("saves TeamAI's address for a server", async () => {
    vi.mocked(deployerApi.setTeamaiUrl).mockResolvedValue({ ...BOX, teamai_url: 'http://teamai.example.ts.net:7440' } as never)
    render(<DeployedTab />)
    const row = within(await screen.findByRole('group', { name: 'Server box' }))
    await userEvent.type(row.getByLabelText("TeamAI's address for this server"), 'http://teamai.example.ts.net:7440')
    await userEvent.click(row.getByRole('button', { name: 'Save address' }))
    expect(deployerApi.setTeamaiUrl).toHaveBeenCalledWith('box', 'http://teamai.example.ts.net:7440')
  })

  it('runs the local setup and shows its output', async () => {
    vi.mocked(deployerApi.setupLocal).mockResolvedValue({ ok: false, output: 'unsupported distro: arch' })
    render(<DeployedTab />)
    const local = within(await screen.findByRole('group', { name: 'This machine' }))
    await userEvent.click(local.getByRole('button', { name: 'Set up this machine' }))
    expect(deployerApi.setupLocal).toHaveBeenCalled()
    expect(await local.findByRole('alert')).toHaveTextContent('unsupported distro: arch')
  })

  it('hides Set up this machine once it is set up', async () => {
    vi.mocked(deployerApi.servers).mockResolvedValue([BOX, { name: 'local', state: 'connected' }] as never)
    render(<DeployedTab />)
    const local = within(await screen.findByRole('group', { name: 'This machine' }))
    expect(local.getByText('connected')).toBeInTheDocument()
    expect(local.queryByRole('button', { name: 'Set up this machine' })).toBeNull()
  })

  it('turns the listener on with its port and shows the router and https warning', async () => {
    vi.mocked(deployerApi.setListener).mockResolvedValue({ enabled: true, port: 7443, running: true })
    render(<DeployedTab />)
    const block = within(await screen.findByRole('group', { name: 'Listener for servers' }))
    expect(block.getByText(/router in front of this machine must forward/)).toBeInTheDocument()
    expect(block.getByText(/without https in front/)).toBeInTheDocument()
    await userEvent.type(block.getByLabelText('Listener port'), '7443')
    await userEvent.click(block.getByLabelText('Listener on'))
    expect(deployerApi.setListener).toHaveBeenCalledWith(true, 7443)
    expect(await block.findByText(/Listening on 0\.0\.0\.0:7443/)).toBeInTheDocument()
  })
})

describe('AddServerWizard', () => {
  it('walks 1→4 with the calls in order', async () => {
    vi.mocked(deployerApi.addServer).mockResolvedValue({ name: 'web', address: 'server.example', port: 22, state: 'new' } as never)
    vi.mocked(deployerApi.scan).mockResolvedValue(FP)
    vi.mocked(deployerApi.confirm).mockResolvedValue({
      name: 'web', address: 'server.example', port: 22, state: 'connected',
      info: { helper: 1, distro: 'debian 12', python: '3.12.3', bwrap: true, passt: true, linger: true, disk_free_mb: 9000 },
    } as never)
    render(<DeployedTab />)
    await screen.findByRole('group', { name: 'Server box' })
    const wiz = within(screen.getByRole('region', { name: 'Add a server' }))

    // Step 1 is open, the others are not yet.
    expect(wiz.queryByRole('button', { name: 'I ran it — check the connection' })).toBeNull()
    await fillStep1()
    await userEvent.click(wiz.getByRole('button', { name: 'Add the server and continue' }))
    expect(deployerApi.addServer).toHaveBeenCalledWith('web', 'server.example', 22)

    // Step 2: log in as root, then the script with its one Copy.
    expect(await wiz.findByText(/Log in to the server as root, the way you usually do/)).toBeInTheDocument()
    expect(deployerApi.setupScript).toHaveBeenCalledWith('web')
    expect(await wiz.findByTestId('setup-script')).toHaveTextContent('echo prepare team-ai')
    expect(wiz.getByText(/web — team-ai@server\.example:22/)).toBeInTheDocument() // step 1 collapsed
    expect(wiz.queryByLabelText('Server name')).toBeNull()
    expect(wiz.getAllByRole('button', { name: /^Copy/ })).toHaveLength(1)
    await userEvent.click(wiz.getByRole('button', { name: 'I ran it — check the connection' }))
    expect(deployerApi.scan).toHaveBeenCalledWith('web')

    // Step 3: the fingerprint and the compare command with its own Copy.
    expect(await wiz.findByText(FP)).toBeInTheDocument()
    expect(wiz.getByTestId('compare-command')).toHaveTextContent('ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub')
    expect(wiz.queryByTestId('setup-script')).toBeNull()
    await userEvent.click(wiz.getByRole('button', { name: 'It matches' }))
    expect(deployerApi.confirm).toHaveBeenCalledWith('web', FP)

    // Step 4.
    expect(await wiz.findByText(/TeamAI pinned the server's host key/)).toBeInTheDocument()
    expect(wiz.getByText(/debian 12/)).toBeInTheDocument()

    const order = [deployerApi.addServer, deployerApi.setupScript, deployerApi.scan, deployerApi.confirm].map(
      (f) => vi.mocked(f).mock.invocationCallOrder[0],
    )
    expect([...order].sort((a, b) => a - b)).toEqual(order)
  })

  it('both Copy buttons copy their own text', async () => {
    vi.mocked(deployerApi.addServer).mockResolvedValue({ name: 'web', address: 'server.example', port: 22, state: 'new' } as never)
    vi.mocked(deployerApi.scan).mockResolvedValue(FP)
    render(<DeployedTab />)
    await screen.findByRole('group', { name: 'Server box' })
    const wiz = within(screen.getByRole('region', { name: 'Add a server' }))
    await fillStep1()
    await userEvent.click(wiz.getByRole('button', { name: 'Add the server and continue' }))
    await wiz.findByTestId('setup-script')
    await userEvent.click(wiz.getByRole('button', { name: 'Copy the setup script' }))
    expect(clipboard.writeText).toHaveBeenLastCalledWith(SCRIPT)
    await userEvent.click(wiz.getByRole('button', { name: 'I ran it — check the connection' }))
    await wiz.findByText(FP)
    await userEvent.click(wiz.getByRole('button', { name: 'Copy the compare command' }))
    expect(clipboard.writeText).toHaveBeenLastCalledWith('ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub')
  })

  it("It doesn't goes back to step 2 with the warning and never confirms", async () => {
    vi.mocked(deployerApi.addServer).mockResolvedValue({ name: 'web', address: 'server.example', port: 22, state: 'new' } as never)
    vi.mocked(deployerApi.scan).mockResolvedValue(FP)
    render(<DeployedTab />)
    await screen.findByRole('group', { name: 'Server box' })
    const wiz = within(screen.getByRole('region', { name: 'Add a server' }))
    await fillStep1()
    await userEvent.click(wiz.getByRole('button', { name: 'Add the server and continue' }))
    await userEvent.click(await wiz.findByRole('button', { name: 'I ran it — check the connection' }))
    await userEvent.click(await wiz.findByRole('button', { name: "It doesn't" }))
    expect(deployerApi.confirm).not.toHaveBeenCalled()
    expect(await wiz.findByRole('alert')).toHaveTextContent('Do not continue: the server that answered is not the one you prepared')
    expect(wiz.getByTestId('setup-script')).toBeInTheDocument()
  })

  it("shows the server's refusals verbatim in an alert", async () => {
    vi.mocked(deployerApi.addServer).mockRejectedValue(new ApiError(409, 'a server with this name exists'))
    render(<DeployedTab />)
    await screen.findByRole('group', { name: 'Server box' })
    const wiz = within(screen.getByRole('region', { name: 'Add a server' }))
    await fillStep1()
    await userEvent.click(wiz.getByRole('button', { name: 'Add the server and continue' }))
    expect(await wiz.findByRole('alert')).toHaveTextContent('a server with this name exists')
    expect(wiz.getByLabelText('Server name')).toBeInTheDocument()
  })

  it('shows a failed scan verbatim and stays on step 2', async () => {
    vi.mocked(deployerApi.addServer).mockResolvedValue({ name: 'web', address: 'server.example', port: 22, state: 'new' } as never)
    vi.mocked(deployerApi.scan).mockRejectedValue(new ApiError(502, 'no ed25519 host key from server.example:22'))
    render(<DeployedTab />)
    await screen.findByRole('group', { name: 'Server box' })
    const wiz = within(screen.getByRole('region', { name: 'Add a server' }))
    await fillStep1()
    await userEvent.click(wiz.getByRole('button', { name: 'Add the server and continue' }))
    await userEvent.click(await wiz.findByRole('button', { name: 'I ran it — check the connection' }))
    expect(await wiz.findByRole('alert')).toHaveTextContent('no ed25519 host key from server.example:22')
    expect(wiz.getByTestId('setup-script')).toBeInTheDocument()
  })

  it('Continue setup opens the wizard on step 2 for that server', async () => {
    vi.mocked(deployerApi.servers).mockResolvedValue([{ ...BOX, state: 'scanned' }, LOCAL] as never)
    render(<DeployedTab />)
    const row = within(await screen.findByRole('group', { name: 'Server box' }))
    await userEvent.click(row.getByRole('button', { name: 'Continue setup' }))
    const wiz = within(screen.getByRole('region', { name: 'Add a server' }))
    expect(await wiz.findByTestId('setup-script')).toBeInTheDocument()
    expect(deployerApi.setupScript).toHaveBeenCalledWith('box')
    expect(deployerApi.addServer).not.toHaveBeenCalled()
  })
})

describe('AddServerWizard, fix round 1', () => {
  it('a copy that cannot reach the clipboard says so and selects the text', async () => {
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true })
    const exec = vi.fn(() => false)
    Object.defineProperty(document, 'execCommand', { value: exec, configurable: true })
    const wiz = await toStep(2)
    await userEvent.click(wiz.getByRole('button', { name: 'Copy the setup script' }))
    expect(exec).toHaveBeenCalledWith('copy')
    expect(await wiz.findByText('Copy failed: select the text and copy it')).toBeInTheDocument()
    expect(wiz.queryByText('Copied')).toBeNull()
    const sel = window.getSelection()
    expect(sel?.anchorNode && wiz.getByTestId('setup-script').contains(sel.anchorNode)).toBe(true)
  })

  it('on plain http the old copy command still copies', async () => {
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true })
    const exec = vi.fn(() => true)
    Object.defineProperty(document, 'execCommand', { value: exec, configurable: true })
    vi.mocked(deployerApi.scan).mockResolvedValue(FP)
    const wiz = await toStep(3)
    await userEvent.click(wiz.getByRole('button', { name: 'Copy the compare command' }))
    expect(exec).toHaveBeenCalledWith('copy')
    expect(await wiz.findByText('Copied')).toBeInTheDocument()
    expect(wiz.queryByText('Copy failed: select the text and copy it')).toBeNull()
  })

  it('a refused confirm keeps step 3 open, and Check again scans for the new fingerprint', async () => {
    vi.mocked(deployerApi.scan).mockResolvedValueOnce(FP).mockResolvedValueOnce('SHA256:NewKey0000')
    vi.mocked(deployerApi.confirm).mockRejectedValue(new ApiError(409, 'that is not the fingerprint TeamAI scanned'))
    const wiz = await toStep(3)
    await userEvent.click(wiz.getByRole('button', { name: 'It matches' }))
    expect(await wiz.findByRole('alert')).toHaveTextContent('that is not the fingerprint TeamAI scanned')
    expect(wiz.getByRole('alert')).not.toHaveTextContent('go back to step 2')
    expect(wiz.getByText(FP)).toBeInTheDocument()
    await userEvent.click(wiz.getByRole('button', { name: 'Check again' }))
    expect(deployerApi.scan).toHaveBeenCalledTimes(2)
    expect(await wiz.findByText('SHA256:NewKey0000')).toBeInTheDocument()
    expect(wiz.queryByRole('alert')).toBeNull()
    expect(wiz.getByRole('button', { name: "It doesn't" })).toBeInTheDocument()
  })

  it('a confirm that could not log in links back to step 2', async () => {
    vi.mocked(deployerApi.scan).mockResolvedValue(FP)
    vi.mocked(deployerApi.confirm).mockRejectedValue(new ApiError(502, 'team-ai@server.example: Permission denied (publickey).'))
    const wiz = await toStep(3)
    await userEvent.click(wiz.getByRole('button', { name: 'It matches' }))
    const alert = await wiz.findByRole('alert')
    expect(alert).toHaveTextContent('team-ai@server.example: Permission denied (publickey).')
    expect(alert).toHaveTextContent('If the script did not finish, go back to step 2')
    await userEvent.click(within(alert).getByRole('button', { name: 'go back to step 2' }))
    expect(wiz.getByTestId('setup-script')).toHaveTextContent('echo prepare team-ai')
    expect(wiz.getByRole('button', { name: 'I ran it — check the connection' })).toBeInTheDocument()
  })

  it('It matches can be clicked again after an error', async () => {
    vi.mocked(deployerApi.scan).mockResolvedValue(FP)
    vi.mocked(deployerApi.confirm)
      .mockRejectedValueOnce(new ApiError(502, 'ssh: connect to host server.example port 22: timed out'))
      .mockResolvedValueOnce({ ...WEB, state: 'connected', info: { helper: 1, distro: 'debian 12', python: '3.12.3' } } as never)
    const wiz = await toStep(3)
    await userEvent.click(wiz.getByRole('button', { name: 'It matches' }))
    await wiz.findByRole('alert')
    await userEvent.click(wiz.getByRole('button', { name: 'It matches' }))
    expect(deployerApi.confirm).toHaveBeenCalledTimes(2)
    expect(await wiz.findByText(/TeamAI pinned the server's host key/)).toBeInTheDocument()
  })

  it('Continue setup on a changed host key re-checks without the script', async () => {
    vi.mocked(deployerApi.servers).mockResolvedValue([{ ...BOX, state: 'host_key_changed' }, LOCAL] as never)
    vi.mocked(deployerApi.scan).mockResolvedValue('SHA256:NewKey0000')
    render(<DeployedTab />)
    const row = within(await screen.findByRole('group', { name: 'Server box' }))
    await userEvent.click(row.getByRole('button', { name: 'Continue setup' }))
    const wiz = within(screen.getByRole('region', { name: 'Add a server' }))
    expect(wiz.getByText("The server's host key changed. Continue only if you reinstalled or re-keyed it.")).toBeInTheDocument()
    expect(wiz.queryByTestId('setup-script')).toBeNull()
    expect(deployerApi.setupScript).not.toHaveBeenCalled()
    await userEvent.click(wiz.getByRole('button', { name: 'Check the connection' }))
    expect(deployerApi.scan).toHaveBeenCalledWith('box')
    expect(await wiz.findByText('SHA256:NewKey0000')).toBeInTheDocument()
    expect(wiz.getByTestId('compare-command')).toBeInTheDocument()
  })

  it('a script that did not load has Retry', async () => {
    vi.mocked(deployerApi.setupScript).mockRejectedValueOnce(new ApiError(500, 'the deploy key could not be made')).mockResolvedValueOnce(SCRIPT)
    vi.mocked(deployerApi.addServer).mockResolvedValue(WEB as never)
    render(<DeployedTab />)
    await screen.findByRole('group', { name: 'Server box' })
    const wiz = within(screen.getByRole('region', { name: 'Add a server' }))
    await fillStep1()
    await userEvent.click(wiz.getByRole('button', { name: 'Add the server and continue' }))
    expect(await wiz.findByRole('alert')).toHaveTextContent('the deploy key could not be made')
    expect(wiz.queryByRole('button', { name: 'Copy the setup script' })).toBeNull()
    await userEvent.click(wiz.getByRole('button', { name: 'Retry' }))
    expect(await wiz.findByRole('button', { name: 'Copy the setup script' })).toBeInTheDocument()
    expect(wiz.getByTestId('setup-script')).toHaveTextContent('echo prepare team-ai')
    expect(wiz.queryByRole('alert')).toBeNull()
  })


  it('the listener chip shows … before it loads', async () => {
    vi.mocked(deployerApi.listener).mockReturnValue(new Promise(() => {}))
    render(<DeployedTab />)
    const block = within(await screen.findByRole('group', { name: 'Listener for servers' }))
    expect(block.getByText('…')).toBeInTheDocument()
  })
})

const DEP = {
  server: 'box', slug: 'flow', version: 1, previous: null, port: 7450, listen_tailnet: false, instance: 'box-flow',
  agents: null, state: 'deployed', step: 'done', error: null, log: [], updated_at: 1763800000, healthy_version: 1,
  health: { name: 'box-flow', slug: 'flow', version: 1, state: 'ok', created_at: 1, last_beat_at: 1763800100, last_ok_at: 1763800100 },
  held: [],
}
const BUILD = (version: number) => ({ slug: 'flow', version, revision: version, built_at: 1, size: 10, manifest: { providers: ['openai'], secrets: ['TOKEN'] } })

describe('Deployed packages', () => {
  it('lists a package under its server with its version, a newer build, health and notes', async () => {
    vi.mocked(api.packages).mockResolvedValue([BUILD(1), BUILD(2)] as never)
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([
      { ...DEP, error: 'v0 was not removed: disk busy', held: ['inbox'] },
      { ...DEP, server: 'local', slug: 'here', instance: 'local-here', health: null },
    ] as never)
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    expect(pkg.getByText('v1')).toBeInTheDocument()
    expect(pkg.getByText('v2 built')).toBeInTheDocument()
    expect(pkg.getByText('healthy')).toBeInTheDocument()
    expect(pkg.getByText('running')).toBeInTheDocument()
    expect(pkg.getByText('v0 was not removed: disk busy')).toBeInTheDocument()
    expect(pkg.getByText(/still accepts the old secret of webhook inbox/)).toBeInTheDocument()
    for (const b of ['Update to v2', 'Runs', 'Stop', 'Remove', 'Settings push', 'Show webhook secret'])
      expect(pkg.getByRole('button', { name: b })).toBeInTheDocument()
    const local = within(screen.getByRole('group', { name: 'Package here on local' }))
    expect(local.getByText('no heartbeat yet')).toBeInTheDocument()
    expect(within(screen.getByRole('group', { name: 'Server box' })).getByRole('group', { name: 'Package flow on box' })).toBeInTheDocument()
  })

  it('shows a failed row in words with its error and log lines, and Start refused verbatim', async () => {
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([
      { ...DEP, state: 'failed', error: 'v1 failed at starting: exit 1', log: ['Traceback', 'boom'], can_start: true },
    ] as never)
    vi.mocked(deployOpsApi.start).mockRejectedValue(new ApiError(422, { problems: ['box/flow failed: deploy or update it instead'] }))
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    expect(pkg.getByText('failed')).toBeInTheDocument()
    expect(pkg.getByText('v1 failed at starting: exit 1')).toBeInTheDocument()
    expect(pkg.getByText(/Traceback/)).toBeInTheDocument()
    await userEvent.click(pkg.getByRole('button', { name: 'Start' }))
    expect(await pkg.findByText('box/flow failed: deploy or update it instead')).toBeInTheDocument()
    expect(deployOpsApi.start).toHaveBeenCalledWith('box', 'flow')
  })

  it('a failed row shows the step it failed at', async () => {
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([
      { ...DEP, state: 'failed', step: 'installing', error: 'at installing: the disk is full' },
    ] as never)
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    expect(pkg.getByText('failed at installing')).toBeInTheDocument()
    expect(pkg.getByText('at installing: the disk is full')).toBeInTheDocument()
  })

  it('forgets a deployment on a server that is gone, only after confirmation', async () => {
    vi.mocked(deployerApi.servers).mockResolvedValue([{ ...BOX, state: 'unreachable' }, LOCAL] as never)
    vi.mocked(deployOpsApi.deployments).mockResolvedValueOnce([DEP] as never).mockResolvedValue([])
    vi.mocked(deployOpsApi.forget).mockResolvedValue({ forgotten: 'box/flow' })
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    await userEvent.click(pkg.getByRole('button', { name: 'Forget this deployment' }))
    expect(
      pkg.getByText(
        'Forget flow on box? TeamAI stops tracking it and does not contact the server. If the server comes back, the package may still be running there.',
        { exact: false },
      ),
    ).toBeInTheDocument()
    expect(deployOpsApi.forget).not.toHaveBeenCalled()
    await userEvent.click(pkg.getByRole('button', { name: 'Forget' }))
    expect(deployOpsApi.forget).toHaveBeenCalledWith('box', 'flow')
    await waitFor(() => expect(screen.queryByRole('group', { name: 'Package flow on box' })).toBeNull())
  })

  it('offers no Forget while the server is connected or still loading', async () => {
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([DEP] as never)
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    expect(pkg.queryByRole('button', { name: 'Forget this deployment' })).toBeNull()
    cleanup()
    vi.mocked(deployerApi.servers).mockResolvedValue([{ ...BOX, state: 'setup_old' }, LOCAL] as never)
    render(<DeployedTab />)
    const old = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    expect(old.queryByRole('button', { name: 'Forget this deployment' })).toBeNull()
  })

  it('a row holding an old webhook secret names the destination to paste the new one into', async () => {
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([{ ...DEP, held: ['inbox'], held_destinations: ['out'] }] as never)
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    expect(pkg.getByText(/still accepts the old secret of webhook inbox from this package/)).toBeInTheDocument()
    expect(pkg.getByText(/Paste the new secret into Settings → Webhooks → Destinations for out, then push the destinations[.]/)).toBeInTheDocument()
  })

  it('shows Start on a failed row only when the backend allows it', async () => {
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([
      { ...DEP, state: 'failed', error: 'at starting: exit 1', can_start: false, update_above: null, healthy_version: null },
    ] as never)
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    expect(pkg.queryByRole('button', { name: 'Start' })).toBeNull()
  })

  it('offers Update to vN on a failed redeploy row the backend would update', async () => {
    vi.mocked(api.packages).mockResolvedValue([BUILD(1), BUILD(2)] as never)
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([
      { ...DEP, state: 'failed', version: 2, healthy_version: 1, error: 'at starting: exit 1', can_start: false, update_above: 1 },
    ] as never)
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    expect(pkg.getByRole('button', { name: 'Update to v2' })).toBeInTheDocument()
    expect(pkg.queryByRole('button', { name: 'Start' })).toBeNull()
  })

  it('stops a running package with no confirmation', async () => {
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([DEP] as never)
    vi.mocked(deployOpsApi.stop).mockResolvedValue({ active: false })
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    await userEvent.click(pkg.getByRole('button', { name: 'Stop' }))
    expect(deployOpsApi.stop).toHaveBeenCalledWith('box', 'flow')
  })

  it('Remove shows the data size before it removes', async () => {
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([DEP] as never)
    vi.mocked(deployOpsApi.size).mockResolvedValue(5_242_880)
    vi.mocked(deployOpsApi.remove).mockResolvedValue({ id: 3, status: 'approved' } as never)
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    await userEvent.click(pkg.getByRole('button', { name: 'Remove' }))
    expect(await pkg.findByText(/its stored data \(5\.0 MB\)/)).toBeInTheDocument()
    expect(deployOpsApi.remove).not.toHaveBeenCalled()
    await userEvent.click(pkg.getByRole('button', { name: 'Remove package' }))
    expect(deployOpsApi.remove).toHaveBeenCalledWith('box', 'flow')
  })

  it('polls every 2 s while a row is running and slows down when none is', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      vi.mocked(deployOpsApi.deployments)
        .mockResolvedValueOnce([{ ...DEP, state: 'deploying', step: 'copying' }] as never)
        .mockResolvedValueOnce([{ ...DEP, state: 'deploying', step: 'starting' }] as never)
        .mockResolvedValue([DEP] as never)
      render(<DeployedTab />)
      const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
      expect(pkg.getByText('deploying: copying')).toBeInTheDocument()
      await vi.advanceTimersByTimeAsync(2_000)
      expect(await pkg.findByText('deploying: starting')).toBeInTheDocument()
      await vi.advanceTimersByTimeAsync(2_000)
      expect(await pkg.findByText('running')).toBeInTheDocument()
      const n = vi.mocked(deployOpsApi.deployments).mock.calls.length
      expect(n).toBe(3)
      await vi.advanceTimersByTimeAsync(10_000)
      expect(vi.mocked(deployOpsApi.deployments).mock.calls.length).toBe(n)
    } finally {
      vi.useRealTimers()
    }
  })

  it("shows and copies the package's webhook secret", async () => {
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([DEP] as never)
    vi.mocked(deployOpsApi.hookSecret).mockResolvedValue('hook-secret-value')
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    await userEvent.click(pkg.getByRole('button', { name: 'Show webhook secret' }))
    expect(await pkg.findByText('hook-secret-value')).toBeInTheDocument()
    await userEvent.click(pkg.getByRole('button', { name: 'Copy webhook secret' }))
    expect(clipboard.writeText).toHaveBeenCalledWith('hook-secret-value')
  })

  it('opens the runs of a package and a run’s events', async () => {
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([DEP] as never)
    vi.mocked(deployOpsApi.runs).mockResolvedValue({ runs: [{ id: 'run-abc123', start: 1763800000, end: 1763800010, status: 'failed', error: 'py: boom' }] })
    vi.mocked(deployOpsApi.run).mockResolvedValue({ events: [{ type: 'node_failed', node_id: 'py', payload: { error: 'boom' } }] })
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    await userEvent.click(pkg.getByRole('button', { name: 'Runs' }))
    await userEvent.click(await pkg.findByRole('button', { name: /run-abc123/ }))
    expect(deployOpsApi.run).toHaveBeenCalledWith('box', 'flow', 'run-abc123')
    expect(await pkg.findByText(/node_failed/)).toBeInTheDocument()
  })

  it('pushes settings with the keys it names, then empties them', async () => {
    vi.mocked(api.packages).mockResolvedValue([BUILD(1)] as never)
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([DEP] as never)
    vi.mocked(deployOpsApi.push).mockResolvedValue({ id: 4, status: 'approved' } as never)
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    await userEvent.click(pkg.getByRole('button', { name: 'Settings push' }))
    const push = pkg.getByRole('button', { name: 'Push and restart' })
    expect(push).toBeDisabled()
    await userEvent.click(pkg.getByLabelText('Replace provider:openai'))
    const field = pkg.getByLabelText('provider:openai')
    expect(field).toHaveAttribute('type', 'password')
    expect(push).toBeDisabled()
    await userEvent.type(field, 'sk-new-key-9999')
    await userEvent.click(pkg.getByLabelText('A new webhook secret'))
    await userEvent.click(push)
    expect(deployOpsApi.push).toHaveBeenCalledWith({
      server: 'box', slug: 'flow', keys: { 'provider:openai': 'sk-new-key-9999' }, destinations: false, rotate_hook: true,
    })
    expect(pkg.queryByDisplayValue('sk-new-key-9999')).toBeNull()
  })

  it('a push must carry a service key never sent, listed under the server with its address', async () => {
    const services = [
      { id: 'site-qdrant', address: '127.0.0.1:6343', takes_key: true, absent: false },
      { id: 'sent-before', address: '127.0.0.1:6344', takes_key: true, absent: false },
      { id: 'keyless', address: '127.0.0.1:6345', takes_key: false, absent: false },
    ]
    vi.mocked(deployerApi.servers).mockResolvedValue([{ ...BOX, services }, LOCAL] as never)
    const build = { ...BUILD(1), manifest: { providers: ['openai'], local_services: ['site-qdrant', 'sent-before', 'keyless'] } }
    vi.mocked(api.packages).mockResolvedValue([build] as never)
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([{ ...DEP, local_keys: ['sent-before'] }] as never)
    vi.mocked(deployOpsApi.push).mockResolvedValue({ id: 4, status: 'approved' } as never)
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    await waitFor(() => expect(deployerApi.servers).toHaveBeenCalled())
    await userEvent.click(pkg.getByRole('button', { name: 'Settings push' }))
    const required = pkg.getByLabelText('Send local:site-qdrant')
    expect(required).toBeChecked()
    expect(required).toBeDisabled()
    expect(pkg.getByText('Send local:site-qdrant (required: never sent)')).toBeInTheDocument()
    expect(pkg.getByLabelText('Replace local:sent-before')).not.toBeChecked()
    expect(pkg.queryByLabelText(/local:keyless/)).toBeNull()
    const group = within(pkg.getByRole('group', { name: 'Service keys on box' }))
    const field = group.getByLabelText('site-qdrant at 127.0.0.1:6343')
    const push = pkg.getByRole('button', { name: 'Push and restart' })
    expect(push).toBeDisabled() // the required key is empty
    await userEvent.type(field, 'qd-key-77aa1c2e9f')
    await userEvent.click(push)
    expect(deployOpsApi.push).toHaveBeenCalledWith({
      server: 'box', slug: 'flow', keys: { 'local:site-qdrant': 'qd-key-77aa1c2e9f' }, destinations: false, rotate_hook: false,
    })
  })

  it('Deploy… opens the deploy dialog for that server', async () => {
    vi.mocked(api.packages).mockResolvedValue([BUILD(1)] as never)
    vi.mocked(deployOpsApi.preview).mockResolvedValue({ summary: 'package: flow v1', keys_needed: [], agent_providers: [], problems: [] })
    render(<DeployedTab />)
    const row = within(await screen.findByRole('group', { name: 'Server box' }))
    await userEvent.click(row.getByRole('button', { name: 'Deploy…' }))
    const dialog = within(await screen.findByRole('dialog', { name: 'Deploy to box' }))
    expect(await dialog.findByText('package: flow v1')).toBeInTheDocument()
    expect(deployOpsApi.preview).toHaveBeenCalledWith('box', 'flow', 1, null)
  })

  it('Copy gives the current webhook secret after a push made a new one', async () => {
    vi.mocked(api.packages).mockResolvedValue([BUILD(1)] as never)
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([DEP] as never)
    vi.mocked(deployOpsApi.hookSecret).mockResolvedValueOnce('old-secret-value').mockResolvedValue('new-secret-value')
    vi.mocked(deployOpsApi.push).mockResolvedValue({ id: 4, status: 'approved' } as never)
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    await userEvent.click(pkg.getByRole('button', { name: 'Show webhook secret' }))
    expect(await pkg.findByText('old-secret-value')).toBeInTheDocument()
    await userEvent.click(pkg.getByRole('button', { name: 'Settings push' }))
    await userEvent.click(pkg.getByLabelText('A new webhook secret'))
    await userEvent.click(pkg.getByRole('button', { name: 'Push and restart' }))
    await waitFor(() => expect(pkg.queryByText('old-secret-value')).toBeNull())
    await userEvent.click(pkg.getByRole('button', { name: 'Copy webhook secret' }))
    await waitFor(() => expect(clipboard.writeText).toHaveBeenLastCalledWith('new-secret-value'))
  })

  it("shows the package's whole webhook URL on the server, with its own Copy", async () => {
    // The running version's manifest names the webhook (the packager may shorten it).
    vi.mocked(api.packages).mockResolvedValue([
      { ...BUILD(1), manifest: { ...BUILD(1).manifest, webhook: 'flow-hook' } },
      { ...BUILD(2), manifest: { ...BUILD(2).manifest, webhook: 'other-hook' } },
    ] as never)
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([DEP] as never)
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    expect(await pkg.findByText('http://127.0.0.1:7450/hooks/flow-hook')).toBeInTheDocument()
    await userEvent.click(pkg.getByRole('button', { name: 'Copy webhook URL' }))
    expect(clipboard.writeText).toHaveBeenCalledWith('http://127.0.0.1:7450/hooks/flow-hook')
  })

  it('a manifest without a webhook name posts to the slug, as the package does', async () => {
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([DEP] as never)
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    expect(await pkg.findByText('http://127.0.0.1:7450/hooks/flow')).toBeInTheDocument()
  })

  it('at rest the list is read again every 30 s, so health and heartbeats stay current', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      vi.mocked(deployOpsApi.deployments)
        .mockResolvedValueOnce([{ ...DEP, health: { ...DEP.health, last_beat_at: null } }] as never)
        .mockResolvedValue([DEP] as never)
      render(<DeployedTab />)
      const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
      expect(pkg.getByText('last heartbeat never')).toBeInTheDocument()
      const n = vi.mocked(deployOpsApi.deployments).mock.calls.length
      await vi.advanceTimersByTimeAsync(29_000)
      expect(vi.mocked(deployOpsApi.deployments).mock.calls.length).toBe(n)
      await vi.advanceTimersByTimeAsync(1_000)
      expect(vi.mocked(deployOpsApi.deployments).mock.calls.length).toBe(n + 1)
      expect(await pkg.findByText(/^last heartbeat (?!never)/)).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('every deployed row shows its last run at rest, read once, not on each poll', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      vi.mocked(deployOpsApi.deployments).mockResolvedValue([
        DEP,
        { ...DEP, slug: 'busy', instance: 'box-busy', state: 'updating', step: 'copying' },
      ] as never)
      vi.mocked(deployOpsApi.runs).mockResolvedValue({ runs: [{ id: 'run-new', start: 1763800000, end: 1763800010, status: 'completed', error: null }] })
      render(<DeployedTab />)
      const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
      expect(await pkg.findByText(/last run .* completed/)).toBeInTheDocument() // Runs never opened
      expect(deployOpsApi.runs).toHaveBeenCalledTimes(1) // the updating row is not read
      expect(deployOpsApi.runs).toHaveBeenCalledWith('box', 'flow')
      await vi.advanceTimersByTimeAsync(6_000) // polls run (a row is updating), the runs are not read again
      expect(vi.mocked(deployOpsApi.deployments).mock.calls.length).toBeGreaterThan(1)
      expect(deployOpsApi.runs).toHaveBeenCalledTimes(1)
    } finally {
      vi.useRealTimers()
    }
  })

  it('a row on a server that is not connected reads no runs', async () => {
    vi.mocked(deployerApi.servers).mockResolvedValue([{ ...BOX, state: 'unreachable' }, LOCAL] as never)
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([DEP] as never)
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    expect(pkg.queryByText(/last run/)).toBeNull()
    expect(deployOpsApi.runs).not.toHaveBeenCalled()
  })

  it('an action reads the last run again', async () => {
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([DEP] as never)
    vi.mocked(deployOpsApi.stop).mockResolvedValue({ active: false })
    vi.mocked(deployOpsApi.runs)
      .mockResolvedValueOnce({ runs: [{ id: 'r1', start: 1763800000, end: 1, status: 'completed', error: null }] })
      .mockResolvedValue({ runs: [{ id: 'r2', start: 1763800500, end: 2, status: 'stopped', error: null }] })
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    expect(await pkg.findByText(/last run .* completed/)).toBeInTheDocument()
    await userEvent.click(pkg.getByRole('button', { name: 'Stop' }))
    expect(await pkg.findByText(/last run .* stopped/)).toBeInTheDocument()
  })

  it('Remove package waits for the size, and an unknown size says so', async () => {
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([DEP] as never)
    let fail: (e: unknown) => void = () => {}
    vi.mocked(deployOpsApi.size).mockReturnValue(new Promise((_, r) => (fail = r)))
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    await userEvent.click(pkg.getByRole('button', { name: 'Remove' }))
    expect(pkg.getByRole('button', { name: 'Remove package' })).toBeDisabled()
    fail(new ApiError(502, 'box did not answer'))
    expect(await pkg.findByText(/the size is unknown \(box did not answer\)/)).toBeInTheDocument()
    expect(pkg.getByRole('button', { name: 'Remove package' })).toBeEnabled()
  })

  it('a refused push lists why and leaves the key field empty', async () => {
    vi.mocked(api.packages).mockResolvedValue([BUILD(1)] as never)
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([DEP] as never)
    vi.mocked(deployOpsApi.push).mockRejectedValue(new ApiError(422, 'key provider:openai is too short'))
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    await userEvent.click(pkg.getByRole('button', { name: 'Settings push' }))
    await userEvent.click(pkg.getByLabelText('Replace provider:openai'))
    await userEvent.type(pkg.getByLabelText('provider:openai'), 'sk-new-key-9999')
    await userEvent.click(pkg.getByRole('button', { name: 'Push and restart' }))
    expect(await pkg.findByText('key provider:openai is too short')).toBeInTheDocument()
    expect(pkg.getByLabelText('provider:openai')).toHaveValue('')
  })

  it('a poll that works again clears the poll error', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      vi.mocked(deployOpsApi.deployments)
        .mockResolvedValueOnce([{ ...DEP, state: 'deploying', step: 'copying' }] as never)
        .mockRejectedValueOnce(new ApiError(500, 'database is locked'))
        .mockResolvedValue([{ ...DEP, state: 'deploying', step: 'starting' }] as never)
      render(<DeployedTab />)
      await screen.findByRole('group', { name: 'Package flow on box' })
      await vi.advanceTimersByTimeAsync(2_000)
      expect(await screen.findByText('database is locked')).toBeInTheDocument()
      await vi.advanceTimersByTimeAsync(2_000)
      await waitFor(() => expect(screen.queryByText('database is locked')).toBeNull())
    } finally {
      vi.useRealTimers()
    }
  })

  it('a late answer for an earlier run is not shown', async () => {
    vi.mocked(deployOpsApi.deployments).mockResolvedValue([DEP] as never)
    vi.mocked(deployOpsApi.runs).mockResolvedValue({
      runs: [
        { id: 'run-one', start: 1, end: 2, status: 'failed', error: null },
        { id: 'run-two', start: 3, end: 4, status: 'completed', error: null },
      ],
    })
    let late: (v: { events: unknown[] }) => void = () => {}
    vi.mocked(deployOpsApi.run)
      .mockReturnValueOnce(new Promise((r) => (late = r)) as never)
      .mockResolvedValue({ events: [{ type: 'run_finished', node_id: null, payload: {} }] })
    render(<DeployedTab />)
    const pkg = within(await screen.findByRole('group', { name: 'Package flow on box' }))
    await userEvent.click(pkg.getByRole('button', { name: 'Runs' }))
    await userEvent.click(await pkg.findByRole('button', { name: /run-one/ }))
    await userEvent.click(pkg.getByRole('button', { name: /run-two/ }))
    expect(await pkg.findByText(/run_finished/)).toBeInTheDocument()
    await act(async () => late({ events: [{ type: 'node_failed', node_id: 'py', payload: {} }] }))
    expect(pkg.queryByText(/node_failed/)).toBeNull()
  })
})
