import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import FloatingWindow from '../components/FloatingWindow'

afterEach(cleanup)

describe('FloatingWindow', () => {
  it('closes from its button and moves when its header is dragged', async () => {
    const onClose = vi.fn()
    render(
      <FloatingWindow title="Tickets" subtitle="3 open" onClose={onClose} className="extra">
        body text
      </FloatingWindow>,
    )
    const win = screen.getByRole('dialog', { name: 'Tickets' })
    expect(win).toHaveClass('extra')
    expect(screen.getByText('3 open')).toBeInTheDocument()
    expect(screen.getByText('body text')).toBeInTheDocument()

    const before = { left: win.style.left, top: win.style.top }
    const header = screen.getByText('Tickets').closest('.fw-head') as HTMLElement
    fireEvent.pointerDown(header, { clientX: 100, clientY: 100, pointerId: 1, button: 0 })
    fireEvent.pointerMove(header, { clientX: 160, clientY: 130, pointerId: 1 })
    fireEvent.pointerUp(header, { pointerId: 1 })
    expect(win.style.left).not.toBe(before.left)
    expect(win.style.top).not.toBe(before.top)
    expect(parseFloat(win.style.left) - parseFloat(before.left)).toBe(60)
    expect(parseFloat(win.style.top) - parseFloat(before.top)).toBe(30)

    await userEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(onClose).toHaveBeenCalledOnce()
  })

  it('raises the most recently focused window', () => {
    render(
      <>
        <FloatingWindow title="A" onClose={() => {}}>a</FloatingWindow>
        <FloatingWindow title="B" onClose={() => {}}>b</FloatingWindow>
      </>,
    )
    const a = screen.getByRole('dialog', { name: 'A' })
    const b = screen.getByRole('dialog', { name: 'B' })
    fireEvent.pointerDown(b)
    fireEvent.pointerDown(a)
    expect(Number(a.style.zIndex)).toBeGreaterThan(Number(b.style.zIndex))
  })
})
