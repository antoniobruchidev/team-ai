import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: { agentProfiles: vi.fn(), putAgentProfile: vi.fn(), deleteAgentProfile: vi.fn() },
  }
})

import { ApiError, api } from '../api/client'
import { AgentsTab } from '../components/settings/AgentsTab'

const PROFILES = [
  { name: 'ops', actions: [], tools: [] },
  { name: 'watch', actions: ['rerun_step', 'run_tests'], tools: ['web'] },
]

beforeEach(() => {
  for (const f of Object.values(api)) vi.mocked(f).mockReset()
  vi.mocked(api.agentProfiles).mockResolvedValue(PROFILES)
})
afterEach(cleanup)

/** Profiles start collapsed: open one and return its card. */
async function expand(name: string) {
  const card = within(await screen.findByRole('group', { name }))
  await userEvent.click(card.getByRole('button', { name: `Expand ${name}` }))
  return card
}

describe('AgentsTab', () => {
  it('starts every profile collapsed, its header saying what it allows', async () => {
    render(<AgentsTab />)
    const ops = within(await screen.findByRole('group', { name: 'ops' }))
    const watch = within(screen.getByRole('group', { name: 'watch' }))
    expect(screen.queryByRole('checkbox')).toBeNull()
    expect(ops.getByText('read only')).toBeInTheDocument()
    expect(watch.getByText('3 allowed')).toBeInTheDocument()
    await userEvent.click(watch.getByRole('button', { name: 'Expand watch' }))
    expect(watch.getAllByRole('checkbox')).toHaveLength(6)
    await userEvent.click(watch.getByRole('button', { name: 'Collapse watch' }))
    expect(screen.queryByRole('checkbox')).toBeNull()
  })

  it('lists the profiles with their actions ticked and the line every profile shares', async () => {
    render(<AgentsTab />)
    const watch = await expand('watch')
    expect(watch.getByRole('checkbox', { name: 'Rerun a step' })).toBeChecked()
    expect(watch.getByRole('checkbox', { name: "Run the box's tests" })).toBeChecked()
    expect(watch.getByRole('checkbox', { name: 'Restart its service' })).not.toBeChecked()
    expect(watch.getByRole('checkbox', { name: 'Stop its service' })).not.toBeChecked()
    expect(screen.getByRole('group', { name: 'ops' })).toBeInTheDocument()
    expect(screen.getByText("Every profile can read its box's runs, logs, inside and service logs.")).toBeInTheDocument()
  })

  it('ticks the Claude Code tools of a profile and saves them with its actions', async () => {
    vi.mocked(api.putAgentProfile).mockResolvedValue({ name: 'watch', actions: ['rerun_step', 'run_tests'], tools: ['files', 'web'] })
    render(<AgentsTab />)
    const watch = await expand('watch')
    expect(watch.getByRole('checkbox', { name: 'Web: search and fetch' })).toBeChecked()
    expect(watch.getByRole('checkbox', { name: 'Files: read what the Operator can read; write without asking only in step scratch folders' })).not.toBeChecked()
    expect(watch.getByText("A change to a profile's tools reaches a running Operator at its next Start.")).toBeInTheDocument()
    expect(
      watch.getByText('Tools apply to the whole Operator session: web lets the Operator itself search and fetch without asking, in monitor mode too.'),
    ).toBeInTheDocument()
    await userEvent.click(watch.getByRole('checkbox', { name: 'Files: read what the Operator can read; write without asking only in step scratch folders' }))
    await userEvent.click(watch.getByRole('button', { name: 'Save' }))
    expect(api.putAgentProfile).toHaveBeenCalledWith('watch', ['rerun_step', 'run_tests'], ['web', 'files'])
  })

  it('saves the ticked actions of one profile', async () => {
    vi.mocked(api.putAgentProfile).mockResolvedValue({ name: 'ops', actions: ['stop_service'], tools: [] })
    render(<AgentsTab />)
    const ops = await expand('ops')
    expect(ops.getByRole('button', { name: 'Save' })).toBeDisabled()
    await userEvent.click(ops.getByRole('checkbox', { name: 'Stop its service' }))
    await userEvent.click(ops.getByRole('button', { name: 'Save' }))
    expect(api.putAgentProfile).toHaveBeenCalledWith('ops', ['stop_service'], [])
  })

  it('keeps unsaved ticks of one profile when another is saved', async () => {
    vi.mocked(api.putAgentProfile).mockResolvedValue({ name: 'watch', actions: [], tools: [] })
    render(<AgentsTab />)
    const ops = await expand('ops')
    const watch = await expand('watch')
    await userEvent.click(ops.getByRole('checkbox', { name: 'Rerun a step' }))
    vi.mocked(api.agentProfiles).mockResolvedValue([{ name: 'ops', actions: [], tools: [] }, { name: 'watch', actions: [], tools: [] }])
    await userEvent.click(watch.getByRole('checkbox', { name: 'Rerun a step' }))
    await userEvent.click(watch.getByRole('checkbox', { name: "Run the box's tests" }))
    await userEvent.click(watch.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(api.agentProfiles).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(watch.getByRole('button', { name: 'Save' })).toBeDisabled())
    expect(ops.getByRole('checkbox', { name: 'Rerun a step' })).toBeChecked()
  })

  it('creates a read-only profile, refusing a bad name before asking the server', async () => {
    vi.mocked(api.putAgentProfile).mockResolvedValue({ name: 'night', actions: [], tools: [] })
    render(<AgentsTab />)
    await screen.findByRole('group', { name: 'ops' })
    const name = screen.getByLabelText('Profile name')
    await userEvent.type(name, 'Night')
    await userEvent.click(screen.getByRole('button', { name: 'New profile' }))
    expect(api.putAgentProfile).not.toHaveBeenCalled()
    expect(screen.getByRole('alert')).toHaveTextContent('lowercase letter')
    await userEvent.clear(name)
    await userEvent.type(name, 'night')
    vi.mocked(api.agentProfiles).mockResolvedValue([...PROFILES, { name: 'night', actions: [], tools: [] }])
    await userEvent.click(screen.getByRole('button', { name: 'New profile' }))
    expect(api.putAgentProfile).toHaveBeenCalledWith('night', [])
    const night = within(await screen.findByRole('group', { name: 'night' }))
    expect(night.getByRole('checkbox', { name: 'Rerun a step' })).not.toBeChecked() // the new one opens to be ticked
  })

  it("shows the server's message when a delete is refused", async () => {
    vi.mocked(api.deleteAgentProfile).mockRejectedValue(new ApiError(409, 'profile watch is used by box g1 of wf'))
    render(<AgentsTab />)
    const watch = within(await screen.findByRole('group', { name: 'watch' }))
    await userEvent.click(watch.getByRole('button', { name: 'Delete' })) // Delete works collapsed, and so does its error
    expect(api.deleteAgentProfile).toHaveBeenCalledWith('watch')
    expect(await screen.findByRole('alert')).toHaveTextContent('profile watch is used by box g1 of wf')
    expect(screen.getByRole('group', { name: 'watch' })).toBeInTheDocument()
  })

  it('drops a deleted profile from the list', async () => {
    vi.mocked(api.deleteAgentProfile).mockResolvedValue({ deleted: 'ops' })
    render(<AgentsTab />)
    const ops = within(await screen.findByRole('group', { name: 'ops' }))
    vi.mocked(api.agentProfiles).mockResolvedValue([PROFILES[1]])
    await userEvent.click(ops.getByRole('button', { name: 'Delete' }))
    expect(api.deleteAgentProfile).toHaveBeenCalledWith('ops')
    await screen.findByRole('group', { name: 'watch' })
    expect(screen.queryByRole('group', { name: 'ops' })).toBeNull()
  })
})
