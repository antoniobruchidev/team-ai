import src from '../components/phone/speech.ts?raw'
import { describe, expect, it } from 'vitest'
import { sentences, speakParts } from '../components/phone/speech'

describe('speakParts', () => {
  it('test_parts_code_block_pause', () => {
    const md = 'Before it.\n\n```py\nprint(1)\n```\n\nAfter.\n\n```\nx\n```'
    expect(speakParts(md)).toEqual([
      { say: 'Before it.' },
      { pause: 'code', n: 1 },
      { say: 'After.' },
      { pause: 'code', n: 2 },
    ])
  })
  it('test_parts_table_pause', () => {
    const md = 'Results:\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\nDone.'
    expect(speakParts(md)).toEqual([{ say: 'Results:' }, { pause: 'table', n: 1 }, { say: 'Done.' }])
  })
  it('test_parts_strip_markdown', () => {
    const md = '## Title\n- **bold** and _it_ with `code` and [a link](http://x.y)\n1. second'
    const [p] = speakParts(md)
    expect(p).toEqual({ say: 'Title\nbold and it with code and a link\nsecond' })
  })
  it('splits long text into short sentences', () => {
    const out = sentences('One. Two! ' + 'word '.repeat(80))
    expect(out.slice(0, 2)).toEqual(['One.', 'Two!'])
    expect(out.every((s) => s.length <= 200)).toBe(true)
  })
  it('says link for a bare URL and keeps snake_case', () => {
    expect(speakParts('See https://example.com/a?b=1 and my_var_name now')).toEqual([
      { say: 'See link and my_var_name now' },
    ])
  })
  it('strips emphasis underscores at word boundaries only', () => {
    expect(speakParts('__strong__ and _soft_ end')).toEqual([{ say: 'strong and soft end' }])
  })
  it('keeps a lone asterisk between spaces and strips attached ones', () => {
    expect(speakParts('Compute 5 * 3 now')).toEqual([{ say: 'Compute 5 * 3 now' }])
    expect(speakParts('a* and *b')).toEqual([{ say: 'a and b' }])
  })
  it('skips rules and stray pipes', () => {
    expect(speakParts('Hi.\n\n---\n\nA | B')).toEqual([{ say: 'Hi.\nA B' }])
  })
  it('closes a fence only on the same marker', () => {
    expect(speakParts('```\n~~~\nstill code\n```\nafter')).toEqual([{ pause: 'code', n: 1 }, { say: 'after' }])
  })
  it('an unclosed fence is one code pause', () => {
    expect(speakParts('a\n```\nx\ny')).toEqual([{ say: 'a' }, { pause: 'code', n: 1 }])
  })
  it('uses no regex lookbehind (iOS Safari before 16.4 throws on it)', () => {
    expect(src).not.toContain('(?<')
  })
})
