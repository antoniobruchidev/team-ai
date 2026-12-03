import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, deployerApi: { servers: vi.fn() } }
})

import { deployerApi } from '../api/client'
import StorageSettings from '../components/StorageSettings'
import type { DeployServer, NodeTypeInfo, WfNode } from '../types'

const INFO = {
  name: 'storage', family: 'io', title: 'Storage', description: '', inputs: [], outputs: [], ui: {}, library: null,
  config_schema: {
    properties: {
      kind: { enum: ['managed', 'folder', 'server'], type: 'string' },
      path: { type: 'string' },
      access: { enum: ['read', 'read-write'], type: 'string' },
      cap_gb: { type: 'number' },
      server: { type: 'string' },
      folder: { type: 'string' },
    },
  },
} as unknown as NodeTypeInfo

const SERVERS: DeployServer[] = [
  { name: 'srv', state: 'connected', services: [], folders: [{ name: 'site-content', path: '/srv/site/content' }] },
  { name: 'old', state: 'setup_old', services: [] },
]

let last: Record<string, unknown> = {}
function Host({ start }: { start: Record<string, unknown> }) {
  const [config, setConfig] = useState(start)
  last = config
  const node = { id: 'n', type: 'storage', title: 'S', position: { x: 0, y: 0 }, config } as WfNode
  return <StorageSettings node={node} info={INFO} onChange={(p) => setConfig((c) => ({ ...c, ...p }))} />
}

beforeEach(() => {
  vi.mocked(deployerApi.servers).mockReset().mockResolvedValue(SERVERS)
})
afterEach(cleanup)

describe('StorageSettings', () => {
  it('writes a read-only server folder and shows Read-only', async () => {
    render(<Host start={{ kind: 'managed', access: 'read-write', cap_gb: 10, server: '', folder: '' }} />)
    await userEvent.selectOptions(screen.getByLabelText('kind'), 'server')
    await userEvent.selectOptions(await screen.findByLabelText('server'), 'srv')
    await userEvent.selectOptions(await screen.findByLabelText('folder'), 'site-content')
    expect(screen.getByText('Read-only')).toBeInTheDocument()
    expect(last).toEqual({ kind: 'server', server: 'srv', folder: 'site-content', access: 'read', cap_gb: 10 })
  })

  it('clears server and folder when it goes back to managed', async () => {
    render(<Host start={{ kind: 'server', access: 'read', cap_gb: 10, server: 'srv', folder: 'site-content' }} />)
    await screen.findByLabelText('folder')
    await userEvent.selectOptions(screen.getByLabelText('kind'), 'managed')
    expect(last).toEqual({ kind: 'managed', server: '', folder: '', access: 'read', cap_gb: 10 })
  })

  it('shows only the cap for a managed Storage, as before', () => {
    render(<Host start={{ kind: 'managed', access: 'read', cap_gb: 10 }} />)
    expect(screen.getByLabelText('kind')).toBeInTheDocument()
    expect(screen.getByLabelText('cap_gb')).toBeInTheDocument()
    expect(screen.queryByLabelText('path')).toBeNull()
    expect(screen.queryByLabelText('access')).toBeNull()
    expect(deployerApi.servers).not.toHaveBeenCalled()
  })

  it('shows path, access and cap for a folder Storage, as before', () => {
    render(<Host start={{ kind: 'folder', path: '/data', access: 'read', cap_gb: 10 }} />)
    expect(screen.getByLabelText('path')).toHaveValue('/data')
    expect(screen.getByLabelText('access')).toBeInTheDocument()
    expect(screen.getByLabelText('cap_gb')).toBeInTheDocument()
    expect(screen.queryByLabelText('server')).toBeNull()
  })

  it('says to run the setup step again for a server with an old helper', async () => {
    render(<Host start={{ kind: 'server', access: 'read', cap_gb: 10, server: 'old', folder: '' }} />)
    expect(await screen.findByText("Run this server's setup step again to read its folders.")).toBeInTheDocument()
  })

  it('points at Settings → Deployed when no server lists folders', async () => {
    vi.mocked(deployerApi.servers).mockResolvedValue([{ name: 'local', state: 'connected' }])
    render(<Host start={{ kind: 'server', access: 'read', cap_gb: 10, server: '', folder: '' }} />)
    expect(await screen.findByText(/Settings → Deployed/)).toBeInTheDocument()
  })
})
