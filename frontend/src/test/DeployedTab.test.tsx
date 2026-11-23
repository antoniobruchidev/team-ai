import { cleanup, render, screen, within } from '@testing-library/react'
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

import { ApiError, deployerApi } from '../api/client'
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

  it('Deploy… on a connected server says it comes with the packages list', async () => {
    render(<DeployedTab />)
    const row = within(await screen.findByRole('group', { name: 'Server box' }))
    expect(row.getByRole('button', { name: 'Deploy…' })).toHaveAttribute('title', 'comes with the packages list')
  })

  it('the listener chip shows … before it loads', async () => {
    vi.mocked(deployerApi.listener).mockReturnValue(new Promise(() => {}))
    render(<DeployedTab />)
    const block = within(await screen.findByRole('group', { name: 'Listener for servers' }))
    expect(block.getByText('…')).toBeInTheDocument()
  })
})
