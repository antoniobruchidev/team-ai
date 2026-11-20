import { act, cleanup, render, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { usePhoneDisplays, useTopHeight } from '../components/phone/phoneDisplays'
import { initialRunData, useRun } from '../store/run'
import { useWindows } from '../store/windows'
import { useWorkflow } from '../store/workflow'

const wfNode = (id: string, type: string) => ({ id, type, title: id, position: { x: 0, y: 0 }, config: {} })
const wait = (nodeId: string, iteration: number, schema: Record<string, unknown>) =>
  act(() => useRun.setState({ pendingInputs: [{ nodeId, iteration, prompt: 'Pick', schema }] }))

beforeEach(() => {
  useRun.setState(initialRunData())
  useWindows.setState({ displays: [], ticketsOpen: false })
  useWorkflow.setState({
    workflow: { slug: 'w', nodes: [wfNode('d1', 'display'), wfNode('h', 'human_input')] } as never,
  })
})
afterEach(() => {
  cleanup()
  document.documentElement.style.removeProperty('--phone-top-h')
})

describe('usePhoneDisplays', () => {
  it('opens the Display window of a node waiting for a button', () => {
    renderHook(() => usePhoneDisplays())
    wait('d1', 1, { type: 'string', enum: ['previous', 'next'] })
    expect(useWindows.getState().displays).toEqual(['d1'])
  })

  it('opens the window of a Display waiting inside a box', () => {
    const inner = { nodes: [wfNode('d1', 'display')], edges: [], inputs: [], outputs: [] }
    useWorkflow.setState({ workflow: { slug: 'w', nodes: [{ ...wfNode('g1', 'group'), config: inner }] } as never })
    renderHook(() => usePhoneDisplays())
    wait('g1.d1', 1, { type: 'string', enum: ['keep', 'redo'] })
    expect(useWindows.getState().displays).toEqual(['g1.d1'])
  })

  it('opens nothing for a Human input node or a Display without buttons', () => {
    renderHook(() => usePhoneDisplays())
    wait('h', 1, { type: 'string', enum: ['yes', 'no'] })
    wait('d1', 1, { type: 'string' })
    expect(useWindows.getState().displays).toEqual([])
  })

  it('stays closed after the owner closes it, and opens again on the next wait', () => {
    renderHook(() => usePhoneDisplays())
    wait('d1', 1, { type: 'string', enum: ['next'] })
    act(() => useWindows.getState().closeDisplay('d1'))
    expect(useWindows.getState().displays).toEqual([])
    wait('d1', 2, { type: 'string', enum: ['next'] })
    expect(useWindows.getState().displays).toEqual(['d1'])
  })
})

describe('useTopHeight', () => {
  it('publishes the top bar height and clears it on unmount', () => {
    function Top() {
      return <div ref={useTopHeight()} />
    }
    const { unmount } = render(<Top />)
    expect(document.documentElement.style.getPropertyValue('--phone-top-h')).toMatch(/px$/)
    unmount()
    expect(document.documentElement.style.getPropertyValue('--phone-top-h')).toBe('')
  })
})
