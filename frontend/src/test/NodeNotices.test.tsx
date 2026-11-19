import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import NodeNotices from '../components/nodes/NodeNotices'
import { useLibrary } from '../store/library'
import { useWorkflow } from '../store/workflow'
import type { LibraryRow, NodeTypeInfo, WfNode } from '../types'

const lib = (version: number, secrets: string[] = []): NodeTypeInfo => ({
  name: `lib:shout@${version}`, family: 'library', title: 'Shout', description: '', inputs: [], outputs: [],
  config_schema: {}, ui: {}, library: { name: 'shout', version, effect: 'read', secrets, packages: [] },
})
const node = (type: string): WfNode => ({ id: 'n1', type, title: '', position: { x: 0, y: 0 }, config: { k: 1 } })
const row = (version: number, secrets: { name: string; set: boolean }[]): LibraryRow => ({
  name: 'shout', version, type: `lib:shout@${version}`, title: 'Shout', description: '', effect: 'read',
  secrets, packages: [], used_by: [], last_ran: null, proposal: null, proposed_by: 'owner', approved_at: 1,
})

const retype = vi.fn()
beforeEach(() => {
  retype.mockReset()
  useWorkflow.setState({ registry: [lib(1, ['TOKEN']), lib(2)], issues: [], retypeNode: retype })
  useLibrary.setState({ rows: [row(1, [{ name: 'TOKEN', set: false }]), row(2, [])] })
})
afterEach(cleanup)

describe('node card notices', () => {
  it('says the code waits for approval when the node has that issue', () => {
    useWorkflow.setState({
      issues: [
        { level: 'warning', node_id: 'n1', edge_id: null, message: "code waits for the owner's approval: propose it" },
        { level: 'warning', node_id: 'other', edge_id: null, message: "code waits for the owner's approval: propose it" },
      ],
    })
    render(<NodeNotices node={node('python_code')} info={undefined} />)
    expect(screen.getAllByText('code waits for approval')).toHaveLength(1)
  })

  it('says nothing for a node with no issues', () => {
    const { container } = render(<NodeNotices node={node('python_code')} info={undefined} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('offers the latest version on an old one and Use vM retypes the node keeping its config', async () => {
    render(<NodeNotices node={node('lib:shout@1')} info={lib(1)} />)
    expect(screen.getByText('v1 (latest v2)')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Use v2' }))
    expect(retype).toHaveBeenCalledWith('n1', 'lib:shout@2')
  })

  it('older version notice shows the registry name', () => {
    const old = lib(1)
    old.library!.registry_name = 'shouters[loud][v1]'
    render(<NodeNotices node={node('lib:shout@1')} info={old} />)
    expect(screen.getByText('shouters[loud][v1] (latest v2)')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Use v2' })).toBeInTheDocument()
  })

  it('shows no version notice on the latest version', () => {
    render(<NodeNotices node={node('lib:shout@2')} info={lib(2)} />)
    expect(screen.queryByText(/latest/)).toBeNull()
  })

  it('names each secret that is not set', () => {
    render(<NodeNotices node={node('lib:shout@1')} info={lib(1, ['TOKEN'])} />)
    expect(screen.getByText('secret TOKEN not set')).toBeInTheDocument()
  })

  it('shows no secret notice once it is set', () => {
    useLibrary.setState({ rows: [row(1, [{ name: 'TOKEN', set: true }])] })
    render(<NodeNotices node={node('lib:shout@1')} info={lib(1, ['TOKEN'])} />)
    expect(screen.queryByText(/not set/)).toBeNull()
  })
})
