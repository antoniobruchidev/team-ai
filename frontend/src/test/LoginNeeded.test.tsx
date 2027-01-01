import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import LoginNeeded from '../components/LoginNeeded'

describe('LoginNeeded', () => {
  it('renders the heading and instruction inside the panel', () => {
    render(<LoginNeeded />)
    const panel = screen.getByTestId('login-panel')
    expect(within(panel).getByRole('heading', { name: 'Not signed in' })).toBeTruthy()
    expect(within(panel).getByText('teamai open')).toBeTruthy()
    expect(within(panel).getByText('scripts/login.sh')).toBeTruthy()
    expect(within(panel).getByText(/Connect phone/)).toBeTruthy()
  })

  it('on another device names the command with this address', () => {
    render(<LoginNeeded origin="https://box.example:7443" />)
    expect(screen.getByText('scripts/login.sh --remote --base https://box.example:7443')).toBeTruthy()
  })
})
