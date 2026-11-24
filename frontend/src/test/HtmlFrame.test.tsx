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

  it('puts the CSP before anything else, whatever the page hides', () => {
    for (const page of [
      "<!--<head>--><script>fetch('https://x')</script>",
      "<script>fetch('https://x')</script><head></head>",
      '<title><head></title><p>x</p>',
      '<p>bare</p>',
    ]) {
      expect(withCsp(page)).toBe(META + page)
    }
  })

  it('keeps a leading doctype first', () => {
    expect(withCsp('  <!DOCTYPE html><html><body>x</body></html>')).toBe(
      `  <!DOCTYPE html>${META}<html><body>x</body></html>`,
    )
    expect(withCsp('<p>x</p><!doctype html>')).toBe(META + '<p>x</p><!doctype html>')
  })

  it('leaves the CSP the first child of the parsed head', () => {
    const doc = new DOMParser().parseFromString(
      withCsp('<!doctype html><html><head><title>x</title></head><body>hi</body></html>'), 'text/html')
    expect(doc.head.firstElementChild?.getAttribute('http-equiv')).toBe('Content-Security-Policy')
    const hostile = new DOMParser().parseFromString(withCsp("<!--<head>--><script>1</script>"), 'text/html')
    expect(hostile.head.firstElementChild?.getAttribute('http-equiv')).toBe('Content-Security-Policy')
  })
})
