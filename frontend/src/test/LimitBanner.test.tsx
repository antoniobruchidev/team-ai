import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { workflowLimits: vi.fn() } }
})

import { api } from '../api/client'
import LimitBanner from '../components/LimitBanner'
import { useLimits } from '../store/limits'
import { useRunPanel } from '../store/runpanel'
import { useWorkflow } from '../store/workflow'
import type { Workflow } from '../types'

const TEXT = 'This workflow has paid nodes and no spending limit.'

beforeEach(() => {
  vi.clearAllMocks()
  useLimits.setState({ slug: null, limits: null })
  useRunPanel.setState({ tab: 'Timeline', collapsed: true })
  useWorkflow.setState({ workflow: { slug: 'wf', revision: 1 } as unknown as Workflow, revision: 1 })
})
afterEach(cleanup)

describe('LimitBanner', () => {
  it('banner shows with paid nodes and no limits', async () => {
    vi.mocked(api.workflowLimits).mockResolvedValue({ budget_usd: null, ceiling_usd: null, paid_nodes: ['n1'] })
    render(<LimitBanner />)
    expect(await screen.findByText(TEXT)).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: 'Set a limit' }))
    expect(useRunPanel.getState()).toMatchObject({ tab: 'History', collapsed: false })
  })

  it('banner hidden once a limit is set', async () => {
    vi.mocked(api.workflowLimits).mockResolvedValue({ budget_usd: null, ceiling_usd: null, paid_nodes: ['n1'] })
    render(<LimitBanner />)
    await screen.findByText(TEXT)
    useLimits.getState().set('wf', { budget_usd: 5, ceiling_usd: null, paid_nodes: ['n1'] })
    await waitFor(() => expect(screen.queryByText(TEXT)).toBeNull())
  })

  it('is hidden without paid nodes', async () => {
    vi.mocked(api.workflowLimits).mockResolvedValue({ budget_usd: null, ceiling_usd: null, paid_nodes: [] })
    const { container } = render(<LimitBanner />)
    await waitFor(() => expect(api.workflowLimits).toHaveBeenCalled())
    expect(container.firstChild).toBeNull()
  })

  it('re-reads the limits after a workflow save', async () => {
    vi.mocked(api.workflowLimits).mockResolvedValue({ budget_usd: null, ceiling_usd: null, paid_nodes: [] })
    render(<LimitBanner />)
    await waitFor(() => expect(api.workflowLimits).toHaveBeenCalledTimes(1))
    vi.mocked(api.workflowLimits).mockResolvedValue({ budget_usd: null, ceiling_usd: null, paid_nodes: ['n1'] })
    useWorkflow.setState({ revision: 2 })
    expect(await screen.findByText(TEXT)).toBeTruthy()
  })
})
