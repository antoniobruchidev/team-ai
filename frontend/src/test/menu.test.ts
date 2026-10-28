import { describe, expect, it } from 'vitest'
import { parseMenu } from '../components/phone/menu'

const permission = [
  '● Bash(scripts/test-web.sh)',
  '',
  'Do you want to run scripts/test-web.sh?',
  '❯ 1. Yes',
  "  2. Yes, and don't ask again",
  '  3. No, and tell Claude what to do differently',
  '',
  'Esc to cancel',
]

describe('parseMenu', () => {
  it('test_parses_permission_menu', () => {
    expect(parseMenu(permission)).toEqual([
      { key: '1', label: 'Yes' },
      { key: '2', label: "Yes, and don't ask again" },
      { key: '3', label: 'No, and tell Claude what to do differently' },
    ])
  })

  it('parses with Esc to cancel directly under the menu and blank padding rows', () => {
    const lines = [...permission.slice(0, 6), 'Esc to cancel', '', '', '']
    expect(parseMenu(lines)?.map((c) => c.key)).toEqual(['1', '2', '3'])
  })

  it('test_ignores_numbered_prose_without_cursor', () => {
    expect(parseMenu(['Plan:', '1. Install', '2. Build', '3. Ship', '', '> '])).toBeNull()
  })

  it('ignores a single numbered line, a cursor on a one-line block, and keys out of order', () => {
    expect(parseMenu(['❯ 1. Only'])).toBeNull()
    expect(parseMenu(['❯ 2. A', '  3. B'])).toBeNull()
    expect(parseMenu(['❯ 1. A', '  3. B'])).toBeNull()
  })

  it('needs exactly one cursor', () => {
    expect(parseMenu(['❯ 1. A', '❯ 2. B'])).toBeNull()
  })

  it('test_ignores_menu_scrolled_far_up', () => {
    const below = Array.from({ length: 9 }, (_, i) => `output line ${i}`)
    expect(parseMenu([...permission.slice(2, 6), ...below])).toBeNull()
  })

  it('accepts a menu whose last line is the 8th non-empty row from the bottom', () => {
    const below = Array.from({ length: 7 }, (_, i) => `output line ${i}`)
    expect(parseMenu([...permission.slice(2, 6), '', ...below])).not.toBeNull()
  })

  it('test_joins_wrapped_label', () => {
    const lines = [
      'Do you want to proceed?',
      '❯ 1. Yes',
      "  2. Yes, and don't ask again for",
      '     scripts/test-web.sh commands',
      '  3. No, and tell Claude what to do',
      '     differently',
      'Esc to cancel',
    ]
    expect(parseMenu(lines)).toEqual([
      { key: '1', label: 'Yes' },
      { key: '2', label: "Yes, and don't ask again for scripts/test-web.sh commands" },
      { key: '3', label: 'No, and tell Claude what to do differently' },
    ])
  })

  it('uses the last block when an older menu is above it', () => {
    const lines = ['❯ 1. Old', '  2. Older', 'result', '❯ 1. New', '  2. Newer']
    expect(parseMenu(lines)).toEqual([
      { key: '1', label: 'New' },
      { key: '2', label: 'Newer' },
    ])
  })
})
