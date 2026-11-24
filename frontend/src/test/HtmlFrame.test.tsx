import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import HtmlFrame, { withCsp } from '../components/HtmlFrame'

const META =
  `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; ` +
  `script-src 'unsafe-inline'; img-src data: blob:; font-src data:">`

afterEach(cleanup)

describe('HtmlFrame', () => {
  it('is sandboxed to scripts only and carries the page as srcdoc', () => {
    render(<HtmlFrame html="<p>hi</p>" title="Report" />)
    const frame = screen.getByTitle('Report')
    expect(frame.tagName).toBe('IFRAME')
    expect(frame.getAttribute('sandbox')).toBe('allow-scripts')
    expect(frame.getAttribute('srcdoc')).toContain('<p>hi</p>')
  })

  it('puts the CSP first in an existing head', () => {
    expect(withCsp('<html><head><title>x</title></head><body>hi</body></html>')).toBe(
      `<html><head>${META}<title>x</title></head><body>hi</body></html>`,
    )
    expect(withCsp('<HEAD lang="en"><title>x</title>')).toBe(`<HEAD lang="en">${META}<title>x</title>`)
  })

  it('starts a page without a head with the CSP', () => {
    expect(withCsp('<p>bare</p>')).toBe(`<head>${META}</head><p>bare</p>`)
  })
})
