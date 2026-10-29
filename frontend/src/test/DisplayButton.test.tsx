import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import DisplayButton from '../components/phone/DisplayButton'
import { useWindows } from '../store/windows'
import { useWorkflow } from '../store/workflow'

const wfNode = (id: string, type: string, title = '') => ({ id, type, title, position: { x: 0, y: 0 }, config: {} })
const nodes = (...list: ReturnType<typeof wfNode>[]) =>
  useWorkflow.setState({ workflow: { slug: 'w', nodes: list } as never, registry: [{ name: 'display', title: 'Display' }] as never })

beforeEach(() => useWindows.setState({ displays: [], ticketsOpen: false }))
afterEach(cleanup)

describe('DisplayButton', () => {
  it('is absent when the workflow has no Display node', () => {
    nodes(wfNode('t', 'text'))
    render(<DisplayButton />)
    expect(screen.queryByRole('button', { name: 'Display' })).toBeNull()
  })

  it('opens the only Display window straight away', async () => {
    nodes(wfNode('d1', 'display', 'Doc'), wfNode('t', 'text'))
    render(<DisplayButton />)
    await userEvent.click(screen.getByRole('button', { name: 'Display' }))
    expect(useWindows.getState().displays).toEqual(['d1'])
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('lists several Display nodes by title and opens the one picked', async () => {
    nodes(wfNode('d1', 'display', 'Doc'), wfNode('d2', 'display'))
    render(<DisplayButton />)
    await userEvent.click(screen.getByRole('button', { name: 'Display' }))
    expect(screen.getByRole('menuitem', { name: 'Doc' })).toBeInTheDocument()
    await userEvent.click(screen.getByRole('menuitem', { name: 'Display' })) // untitled: the type title
    expect(useWindows.getState().displays).toEqual(['d2'])
    expect(screen.queryByRole('menu')).toBeNull()
  })
})
