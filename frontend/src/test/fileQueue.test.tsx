import { act, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { closeFileGate, openFileGate, useQueuedSrc } from '../api/fileQueue'

function Probe({ id, group, visible = true }: { id: string; group: string; visible?: boolean }) {
  const { src, done } = useQueuedSrc(`/f/${id}`, group, visible)
  return (
    <button type="button" data-testid={id} data-src={src ?? ''} onClick={done}>
      {id}
    </button>
  )
}
const src = (id: string) => screen.getByTestId(id).getAttribute('data-src')

afterEach(() => openFileGate()) // the suite default

describe('file queue', () => {
  it('holds files until the gate opens', () => {
    closeFileGate()
    render(<Probe id="a" group="g" />)
    expect(src('a')).toBe('')
    act(() => openFileGate())
    expect(src('a')).toBe('/f/a')
  })

  it('lets one file at a time through per group, the next when one is done', () => {
    render(
      <>
        <Probe id="a" group="g" />
        <Probe id="b" group="g" />
        <Probe id="c" group="h" />
      </>,
    )
    expect([src('a'), src('b'), src('c')]).toEqual(['/f/a', '', '/f/c'])
    act(() => screen.getByTestId('a').click())
    expect(src('b')).toBe('/f/b')
  })

  it('starts visible files before the others', () => {
    closeFileGate()
    render(
      <>
        <Probe id="hidden" group="g" visible={false} />
        <Probe id="shown" group="g" visible />
      </>,
    )
    act(() => openFileGate())
    expect([src('hidden'), src('shown')]).toEqual(['', '/f/shown'])
  })

  it('frees the slot when a file unmounts before it finishes', () => {
    const { rerender } = render(
      <>
        <Probe id="a" group="g" />
        <Probe id="b" group="g" />
      </>,
    )
    rerender(<Probe id="b" group="g" />)
    expect(src('b')).toBe('/f/b')
  })
})
