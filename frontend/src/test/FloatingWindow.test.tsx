import { readFileSync } from 'node:fs'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import FloatingWindow from '../components/FloatingWindow'
import { isEditable } from '../components/isEditable'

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

  it('keeps the header inside the viewport when dragged away', () => {
    render(<FloatingWindow title="T" onClose={() => {}}>x</FloatingWindow>)
    const win = screen.getByRole('dialog', { name: 'T' })
    const header = screen.getByText('T').closest('.fw-head') as HTMLElement
    fireEvent.pointerDown(header, { clientX: 100, clientY: 100, pointerId: 1, button: 0 })
    fireEvent.pointerMove(header, { clientX: -5000, clientY: -5000, pointerId: 1 })
    expect(parseFloat(win.style.top)).toBe(0)
    expect(parseFloat(win.style.left)).toBe(0)
    Object.defineProperty(win, 'offsetWidth', { configurable: true, value: 300 })
    fireEvent.pointerMove(header, { clientX: 99999, clientY: 99999, pointerId: 1 })
    expect(parseFloat(win.style.left) + 300).toBe(window.innerWidth)
    expect(parseFloat(win.style.top)).toBeLessThan(window.innerHeight)
    expect(parseFloat(win.style.left)).toBeLessThan(window.innerWidth)
  })

  it('has focus when opened, so Escape closes it without a click', () => {
    const onClose = vi.fn()
    render(<FloatingWindow title="F" onClose={onClose}>x</FloatingWindow>)
    expect(screen.getByRole('dialog', { name: 'F' })).toHaveFocus()
    fireEvent.keyDown(document.activeElement as Element, { key: 'Escape' })
    expect(onClose).toHaveBeenCalledOnce()
  })

  it('closes on Escape', () => {
    const onClose = vi.fn()
    render(<FloatingWindow title="E" onClose={onClose}>x</FloatingWindow>)
    fireEvent.keyDown(screen.getByRole('dialog', { name: 'E' }), { key: 'Escape' })
    expect(onClose).toHaveBeenCalledOnce()
  })

  it('lives in a layer below the modal overlays however often it is raised', () => {
    render(<FloatingWindow title="L" onClose={() => {}}>x</FloatingWindow>)
    const win = screen.getByRole('dialog', { name: 'L' })
    for (let i = 0; i < 100; i++) fireEvent.pointerDown(win)
    const layer = win.parentElement as HTMLElement
    expect(layer.id).toBe('fw-layer')
    const css = readFileSync('src/theme.css', 'utf8')
    const z = (sel: string) => Number(new RegExp(`${sel}\\s*\\{[^}]*?z-index:\\s*(\\d+)`).exec(css)?.[1])
    expect(z('#fw-layer')).toBeLessThan(z('\\.hid-overlay'))
  })

  it('lives above the canvas but below every menu, dropdown and toast', () => {
    const css = readFileSync('src/theme.css', 'utf8')
    const z = (sel: string) => Number(new RegExp(`${sel}\\s*\\{[^}]*?z-index:\\s*(\\d+)`).exec(css)?.[1])
    for (const sel of ['\\.wf-picker-list', '\\.issues-list', '\\.edge-menu', '\\.runs-list', '\\.toasts']) {
      expect(z('#fw-layer'), sel).toBeLessThan(z(sel))
    }
    expect(z('#fw-layer')).toBeGreaterThan(0)
  })

  it('keeps its keys from the canvas: nokey for React Flow, and isEditable for the B shortcut', () => {
    render(<FloatingWindow title="K" onClose={() => {}}><button>inside</button></FloatingWindow>)
    const win = screen.getByRole('dialog', { name: 'K' })
    expect(win).toHaveClass('nokey')
    expect(isEditable(win)).toBe(true)
    expect(isEditable(screen.getByText('inside'))).toBe(true)
    expect(isEditable(document.body)).toBe(false)
  })

  it('cascades each new window from the last and wraps at the viewport edge', () => {
    const left = (name: string) => parseFloat(screen.getByRole('dialog', { name }).style.left)
    const top = (name: string) => parseFloat(screen.getByRole('dialog', { name }).style.top)
    render(
      <>
        <FloatingWindow title="A" onClose={() => {}}>a</FloatingWindow>
        <FloatingWindow title="B" onClose={() => {}}>b</FloatingWindow>
      </>,
    )
    expect(left('B') - left('A')).toBe(24)
    expect(top('B') - top('A')).toBe(24)
    const prev = window.innerWidth
    window.innerWidth = left('B') + 24 + 480 - 1 // the next one would not fit
    try {
      render(<FloatingWindow title="C" onClose={() => {}}>c</FloatingWindow>)
      expect(left('C')).toBe(80)
      expect(top('C')).toBe(80)
    } finally {
      window.innerWidth = prev
    }
  })
  it('given a size, opens whole on screen when it fits and at the corner when it does not', () => {
    const w = window.innerWidth, h = window.innerHeight
    const pos = (name: string) => {
      const d = screen.getByRole('dialog', { name })
      return [parseFloat(d.style.left), parseFloat(d.style.top)]
    }
    try {
      window.innerWidth = 1200
      window.innerHeight = 800
      render(<FloatingWindow title="Big" size={{ w: 1100, h: 780 }} onClose={() => {}}>b</FloatingWindow>)
      const [l, t] = pos('Big')
      expect(l).toBeGreaterThanOrEqual(0)
      expect(t).toBeGreaterThanOrEqual(0)
      expect(l + 1100).toBeLessThanOrEqual(1200)
      expect(t + 780).toBeLessThanOrEqual(800)
      window.innerWidth = 600
      window.innerHeight = 400
      render(<FloatingWindow title="Huge" size={{ w: 1100, h: 780 }} onClose={() => {}}>b</FloatingWindow>)
      expect(pos('Huge')).toEqual([0, 0])
      // without a size the cascade is as before: 24px from the last one
      render(<FloatingWindow title="Plain" onClose={() => {}}>p</FloatingWindow>)
      expect(pos('Plain')).toEqual([24, 24])
    } finally {
      window.innerWidth = w
      window.innerHeight = h
    }
  })
})
