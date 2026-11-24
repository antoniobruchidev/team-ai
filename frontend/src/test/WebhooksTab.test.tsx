import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: { webhooks: vi.fn(), workflows: vi.fn(), putWebhook: vi.fn(), rotateWebhook: vi.fn(), deleteWebhook: vi.fn(),
      destinations: vi.fn(), putDestination: vi.fn(), deleteDestination: vi.fn(),
    },
  }
})

vi.mock('../components/workflowActions', () => ({ openRun: vi.fn() }))

import { ApiError, api } from '../api/client'
import { openRun } from '../components/workflowActions'
import { WebhooksTab } from '../components/settings/WebhooksTab'

const HOOKS = [
  {
    name: 'deploy',
    slug: 'build-site',
    enabled: true,
    created_at: 1763799000,
    posts: [
      { at: 1763800300, status: 401, outcome: 'bad signature', run_id: null, count: 30 },
      { at: 1763800000, status: 202, outcome: 'started', run_id: 'r1abcdef99', count: 1 },
    ],
  },
]
const WORKFLOWS = [
  { slug: 'build-site', name: 'Build site' },
  { slug: 'other', name: 'Other' },
]

beforeEach(() => {
  for (const f of Object.values(api)) vi.mocked(f).mockReset()
  vi.mocked(openRun).mockReset()
  vi.mocked(api.webhooks).mockResolvedValue(HOOKS)
  vi.mocked(api.workflows).mockResolvedValue(WORKFLOWS as never)
  vi.mocked(api.destinations).mockResolvedValue([{ name: 'alerts', url: 'https://example.test/in' }])
})
afterEach(cleanup)

describe('WebhooksTab', () => {
  it('lists a webhook with its workflow, switch and last posts', async () => {
    render(<WebhooksTab />)
    const card = within(await screen.findByRole('group', { name: 'deploy' }))
    expect(card.getByText('Build site')).toBeInTheDocument()
    expect(card.getByRole('checkbox', { name: 'Enabled' })).toBeChecked()
    expect(card.getByText(/401 bad signature ×30/)).toBeInTheDocument()
    expect(card.getByText(/202 started/)).toBeInTheDocument()
    await userEvent.click(card.getByRole('checkbox', { name: 'Enabled' }))
    expect(api.putWebhook).toHaveBeenCalledWith('deploy', 'build-site', false)
  })

  it('moves a webhook to another workflow, keeping its name and secret', async () => {
    vi.mocked(api.putWebhook).mockResolvedValue({ ...HOOKS[0], slug: 'other' })
    render(<WebhooksTab />)
    const card = within(await screen.findByRole('group', { name: 'deploy' }))
    const picker = card.getByRole('combobox', { name: 'Workflow of deploy' })
    expect(picker).toHaveValue('build-site')
    await userEvent.selectOptions(picker, 'other')
    expect(api.putWebhook).toHaveBeenCalledWith('deploy', 'other', true)
    expect(api.rotateWebhook).not.toHaveBeenCalled()
  })

  it('shows why a webhook cannot move to a workflow', async () => {
    vi.mocked(api.putWebhook).mockRejectedValue(new ApiError(400, 'Other has no Webhook input node'))
    render(<WebhooksTab />)
    const card = within(await screen.findByRole('group', { name: 'deploy' }))
    await userEvent.selectOptions(card.getByRole('combobox', { name: 'Workflow of deploy' }), 'other')
    expect(await card.findByRole('alert')).toHaveTextContent('Other has no Webhook input node')
  })

  it('makes a webhook, shows the secret once and clears it on close', async () => {
    vi.mocked(api.putWebhook).mockResolvedValue({ ...HOOKS[0], name: 'new', secret: 's3cret-value' })
    render(<WebhooksTab />)
    await screen.findByRole('group', { name: 'deploy' })
    await userEvent.type(screen.getByLabelText('Webhook name'), 'new')
    await userEvent.selectOptions(screen.getByLabelText('Workflow'), 'other')
    await userEvent.click(screen.getByRole('button', { name: 'New webhook' }))
    expect(api.putWebhook).toHaveBeenCalledWith('new', 'other', true)
    expect(await screen.findByText('s3cret-value')).toBeInTheDocument()
    expect(screen.getByText('Copy it now: it is not shown again.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Copy secret' })).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Close secret' }))
    expect(screen.queryByText('s3cret-value')).toBeNull()
  })

  it('shows the server message for a refused webhook as returned', async () => {
    vi.mocked(api.putWebhook).mockRejectedValue(new ApiError(400, 'workflow other has no Webhook input'))
    render(<WebhooksTab />)
    await screen.findByRole('group', { name: 'deploy' })
    await userEvent.type(screen.getByLabelText('Webhook name'), 'new')
    await userEvent.click(screen.getByRole('button', { name: 'New webhook' }))
    expect(await screen.findByText('workflow other has no Webhook input')).toBeInTheDocument()
  })

  it('rotates only after confirmation, then shows the new secret', async () => {
    vi.mocked(api.rotateWebhook).mockResolvedValue({ secret: 'rotated-secret' })
    render(<WebhooksTab />)
    const card = within(await screen.findByRole('group', { name: 'deploy' }))
    await userEvent.click(card.getByRole('button', { name: 'Rotate' }))
    expect(screen.getByText('Senders using the old secret stop working.')).toBeInTheDocument()
    expect(api.rotateWebhook).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: 'Confirm rotate' }))
    expect(api.rotateWebhook).toHaveBeenCalledWith('deploy')
    expect(await screen.findByText('rotated-secret')).toBeInTheDocument()
  })

  it('after a rotate, says which destination needs the new secret', async () => {
    vi.mocked(api.rotateWebhook).mockResolvedValue({
      secret: 'rotated-secret', held_by: ['box/flow'], destinations: ['out'],
      hint: 'Paste the new secret into Settings → Webhooks → Destinations for out, then push the destinations.',
    })
    render(<WebhooksTab />)
    const card = within(await screen.findByRole('group', { name: 'deploy' }))
    await userEvent.click(card.getByRole('button', { name: 'Rotate' }))
    await userEvent.click(screen.getByRole('button', { name: 'Confirm rotate' }))
    expect(await screen.findByText('rotated-secret')).toBeInTheDocument()
    expect(screen.getByText('Paste the new secret into Settings → Webhooks → Destinations for out, then push the destinations.')).toBeInTheDocument()
  })

  it('deletes only after confirmation', async () => {
    vi.mocked(api.deleteWebhook).mockResolvedValue({})
    render(<WebhooksTab />)
    const card = within(await screen.findByRole('group', { name: 'deploy' }))
    await userEvent.click(card.getByRole('button', { name: 'Delete' }))
    expect(api.deleteWebhook).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: 'Confirm delete' }))
    expect(api.deleteWebhook).toHaveBeenCalledWith('deploy')
  })

  it('shows how to sign a post', async () => {
    render(<WebhooksTab />)
    await screen.findByRole('group', { name: 'deploy' })
    const example = screen.getByTestId('sign-example')
    expect(example.textContent).toContain('POST /hooks/<name>')
    expect(example.textContent).toContain('X-TeamAI-Timestamp')
    expect(example.textContent).toContain('X-TeamAI-Signature: sha256=')
  })

  it('shows post times in their real year, not 1970', async () => {
    render(<WebhooksTab />)
    const card = within(await screen.findByRole('group', { name: 'deploy' }))
    const year = String(new Date(1763800000 * 1000).getFullYear())
    expect(year).toBe('2025')
    expect(card.getByText(/202 started/).textContent).toContain(year)
    expect(card.queryByText(/1970/)).toBeNull()
  })

  it('opens the run a good post started', async () => {
    render(<WebhooksTab />)
    const card = within(await screen.findByRole('group', { name: 'deploy' }))
    const link = card.getByRole('button', { name: /Open run #r1abcd/ })
    await userEvent.click(link)
    expect(openRun).toHaveBeenCalledWith('build-site', 'r1abcdef99')
  })

  it('refuses a name already taken without calling the server', async () => {
    render(<WebhooksTab />)
    await screen.findByRole('group', { name: 'deploy' })
    await userEvent.type(screen.getByLabelText('Webhook name'), 'deploy')
    await userEvent.click(screen.getByRole('button', { name: 'New webhook' }))
    expect(screen.getByText('a webhook named deploy exists')).toBeInTheDocument()
    expect(api.putWebhook).not.toHaveBeenCalled()
  })

  it('reloads the list on Refresh', async () => {
    render(<WebhooksTab />)
    await screen.findByRole('group', { name: 'deploy' })
    expect(api.webhooks).toHaveBeenCalledTimes(1)
    await userEvent.click(screen.getByRole('button', { name: 'Refresh' }))
    expect(api.webhooks).toHaveBeenCalledTimes(2)
  })

  describe('Destinations', () => {
    it('adds one with a secret, then never shows the secret again', async () => {
      vi.mocked(api.putDestination).mockResolvedValue({ name: 'ops', url: 'https://example.test/ops' })
      render(<WebhooksTab />)
      await screen.findByRole('group', { name: 'Destination alerts' })
      await userEvent.type(screen.getByLabelText('Destination name'), 'ops')
      await userEvent.type(screen.getByLabelText('New destination URL'), 'https://example.test/ops')
      await userEvent.type(screen.getByLabelText('New destination secret'), 'dest-s3cret')
      await userEvent.click(screen.getByRole('button', { name: 'Add destination' }))
      expect(api.putDestination).toHaveBeenCalledWith('ops', 'https://example.test/ops', 'dest-s3cret')
      expect(await screen.findByLabelText('Destination name')).toHaveValue('')
      expect(screen.getByLabelText('New destination secret')).toHaveValue('')
      expect(document.body.textContent).not.toContain('dest-s3cret')
    })

    it('edits the URL without a secret, and deletes only after confirmation', async () => {
      vi.mocked(api.putDestination).mockResolvedValue({ name: 'alerts', url: 'https://example.test/new' })
      render(<WebhooksTab />)
      const card = within(await screen.findByRole('group', { name: 'Destination alerts' }))
      await userEvent.click(card.getByRole('button', { name: 'Edit' }))
      const url = card.getByLabelText('Destination URL')
      await userEvent.clear(url)
      await userEvent.type(url, 'https://example.test/new')
      await userEvent.click(card.getByRole('button', { name: 'Save destination' }))
      expect(api.putDestination).toHaveBeenCalledWith('alerts', 'https://example.test/new', undefined)
      await userEvent.click(card.getByRole('button', { name: 'Delete' }))
      expect(api.deleteDestination).not.toHaveBeenCalled()
      await userEvent.click(card.getByRole('button', { name: 'Confirm delete destination' }))
      expect(api.deleteDestination).toHaveBeenCalledWith('alerts')
    })
  })
})
