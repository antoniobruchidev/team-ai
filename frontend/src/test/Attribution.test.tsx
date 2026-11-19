import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import Attribution from '../components/Attribution'

describe('Attribution', () => {
  it('links "Built on TeamAI by Antonio Bruchi" to antoniobruchi.dev in a new tab', () => {
    render(<Attribution />)
    const link = screen.getByRole('link', { name: 'Built on TeamAI by Antonio Bruchi' })
    expect(link.getAttribute('href')).toBe('https://antoniobruchi.dev')
    expect(link.getAttribute('target')).toBe('_blank')
    expect(link.getAttribute('rel')).toContain('noopener')
  })
})
