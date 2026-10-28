import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'

import Markdown, { renderMarkdown } from '../components/Markdown'

afterEach(cleanup)

describe('renderMarkdown', () => {
  it('drops raw HTML and scripts', () => {
    const html = renderMarkdown('hi <script>alert(1)</script><iframe src="https://x"></iframe><b onclick="x()">b</b>')
    expect(html).not.toMatch(/<script|<iframe|onclick/)
  })

  it('drops block-level raw HTML', () => {
    const html = renderMarkdown('<div onmouseover="x()">hi</div>\n\n<script>alert(1)</script>\n\n<style>a{}</style>')
    expect(html).not.toMatch(/<div|<script|<style|onmouseover/)
  })

  it('keeps http, https and mailto links only, opening in a new tab', () => {
    const html = renderMarkdown('[a](https://a.example) [b](javascript:alert(1)) [c](mailto:x@y.z) [d](data:text/html,x)')
    const doc = new DOMParser().parseFromString(html, 'text/html')
    const hrefs = [...doc.querySelectorAll('a')].map((a) => a.getAttribute('href'))
    expect(hrefs).toEqual(['https://a.example', 'mailto:x@y.z'])
    for (const a of doc.querySelectorAll('a')) {
      expect(a.getAttribute('target')).toBe('_blank')
      expect(a.getAttribute('rel')).toBe('noopener noreferrer')
    }
    expect(doc.body.textContent).toContain('b')
  })

  it('shows images as links and never loads them', () => {
    const html = renderMarkdown('![cat](https://img.example/cat.png) <img src=x onerror="alert(1)">')
    expect(html).not.toMatch(/<img/)
    expect(html).toMatch(/href="https:\/\/img\.example\/cat\.png"/)
    expect(html).toMatch(/>cat</)
  })

  it('links an image without alt text by its URL', () => {
    const html = renderMarkdown('![](https://img.example/a.png)')
    expect(html).toMatch(/>https:\/\/img\.example\/a\.png</)
  })

  it('renders headings, lists, code and tables', () => {
    const html = renderMarkdown(
      '# Title\n\n- one\n- two\n\n```\nlet x = 1\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n',
    )
    const doc = new DOMParser().parseFromString(html, 'text/html')
    expect(doc.querySelector('h1')?.textContent).toBe('Title')
    expect(doc.querySelectorAll('li')).toHaveLength(2)
    expect(doc.querySelector('pre > code')?.textContent).toContain('let x = 1')
    expect(doc.querySelectorAll('th')).toHaveLength(2)
    expect(doc.querySelectorAll('td')).toHaveLength(2)
  })

  it('does not leak the link hook to other DOMPurify users', async () => {
    const { default: DOMPurify } = await import('dompurify')
    expect(DOMPurify.sanitize('<a href="https://a.example">x</a>')).not.toMatch(/target/)
  })
})

describe('Markdown', () => {
  it('renders sanitized markdown into the page', () => {
    render(<Markdown text={'**bold** <script>x</script>'} />)
    expect(screen.getByText('bold').tagName).toBe('STRONG')
    expect(document.querySelector('script')).toBeNull()
  })
})
