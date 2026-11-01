import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { secrets: vi.fn(), library: vi.fn(), nodeLastRun: vi.fn(), nodeHistory: vi.fn() } }
})

import { api } from '../api/client'
import Inspector from '../components/Inspector'
import { useWorkflow } from '../store/workflow'
import type { NodeTypeInfo } from '../types'

const info = (extra: Partial<NodeTypeInfo>): NodeTypeInfo => ({
  name: 'video_render', family: 'media', title: 'Video render', description: '', inputs: [], outputs: [],
  config_schema: {}, ui: {}, library: null, ...extra,
})

const select = (i: NodeTypeInfo) =>
  useWorkflow.setState({
    registry: [i],
    selectedId: 'n1',
    workflow: { slug: 'w', nodes: [{ id: 'n1', type: i.name, title: 'V', position: { x: 0, y: 0 }, config: {} }] } as never,
  })

beforeEach(() => {
  vi.mocked(api.secrets).mockReset().mockResolvedValue({ secrets: [{ name: 'TOGETHER_API_KEY', set: false }], exposed: false } as never)
  vi.mocked(api.library).mockReset().mockResolvedValue([])
})
afterEach(cleanup)

describe('Inspector secrets for built-ins', () => {
  it('shows a secret field for a built-in that declares secrets', async () => {
    select(info({ secrets: ['TOGETHER_API_KEY'], spends_money: true }))
    render(<Inspector />)
    expect(await screen.findByLabelText('TOGETHER_API_KEY')).toBeInTheDocument()
  })

  it('shows none for a built-in without secrets', async () => {
    select(info({ name: 'text', family: 'context' }))
    render(<Inspector />)
    await Promise.resolve()
    expect(screen.queryByText('Secrets')).toBeNull()
  })
})
