import { act, cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import HumanInputDialog from '../components/HumanInputDialog'
import { initialRunData, useRun } from '../store/run'
import { useWindows } from '../store/windows'
import { useWorkflow } from '../store/workflow'

const wfNode = (id: string, type: string) => ({ id, type, title: id, position: { x: 0, y: 0 }, config: {} })
const wait = (nodeId: string, schema: Record<string, unknown>) =>
  act(() => useRun.setState({ pendingInputs: [{ nodeId, iteration: 1, prompt: 'Pick', schema }] }))

beforeEach(() => {
  useRun.setState(initialRunData())
  useWindows.setState({ displays: [], ticketsOpen: false })
  useWorkflow.setState({ workflow: { slug: 'w', nodes: [wfNode('d1', 'display'), wfNode('h', 'human_input')] } as never })
})
afterEach(cleanup)

describe('HumanInputDialog', () => {
  it('never shows the free-text modal for a Display with buttons; it opens the Display window', () => {
    render(<HumanInputDialog />)
    wait('d1', { type: 'string', enum: ['keep', 'revise'] })
    expect(screen.queryByRole('dialog', { name: 'Human input' })).toBeNull()
    expect(useWindows.getState().displays).toEqual(['d1'])
  })

  it('never shows it for a Display inside a box either, and titles a Human input inside by its title', () => {
    const inner = { nodes: [wfNode('d1', 'display'), { ...wfNode('h', 'human_input'), title: 'Ask me' }], edges: [], inputs: [], outputs: [] }
    useWorkflow.setState({ workflow: { slug: 'w', nodes: [{ ...wfNode('g1', 'group'), config: inner }] } as never })
    render(<HumanInputDialog />)
    wait('g1.d1', { type: 'string', enum: ['keep', 'revise'] })
    expect(screen.queryByRole('dialog', { name: 'Human input' })).toBeNull()
    expect(useWindows.getState().displays).toEqual(['g1.d1'])
    wait('g1.h', { type: 'string' })
    expect(screen.getByRole('dialog', { name: 'Human input' })).toHaveTextContent('Ask me')
  })

  it('still asks for a Human input node', () => {
    render(<HumanInputDialog />)
    wait('h', { type: 'string' })
    expect(screen.getByRole('dialog', { name: 'Human input' })).toBeInTheDocument()
  })
})
