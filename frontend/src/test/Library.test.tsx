import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { library: vi.fn(), secrets: vi.fn() } }
})
vi.mock('../components/LibraryView', () => ({
  default: ({ onClose }: { onClose: () => void }) => (
    <div role="dialog" aria-label="Node library">
      <button onClick={onClose}>close view</button>
    </div>
  ),
}))

import { api } from '../api/client'
import Library from '../components/Library'
import { useWorkflow } from '../store/workflow'
import type { NodeTypeInfo } from '../types'

const t = (name: string, title: string, family: string, library: NodeTypeInfo['library'] = null): NodeTypeInfo => ({
  name, family, title, description: '', inputs: [], outputs: [], config_schema: {}, ui: {}, library,
})
const lib = (version: number) =>
  t(`lib:shout@${version}`, 'Shout', 'library', { name: 'shout', version, effect: 'read', secrets: [], packages: [] })

beforeEach(() => {
  vi.mocked(api.library).mockResolvedValue([])
  useWorkflow.setState({
    registry: [t('text', 'Text', 'context'), lib(1), lib(3), lib(2), t('lib:other@1', 'Other', 'library', {
      name: 'other', version: 1, effect: 'write', secrets: [], packages: [],
    })],
  })
})
afterEach(cleanup)

const reg = (name: string, version: number, family: string, variant: string, description = '') => ({
  ...t(`lib:${name}@${version}`, name, 'library', {
    name, version, effect: 'read', secrets: [], packages: [], family, variant,
    registry_name: `${family}[${variant}][v${version}]`,
  }),
  description,
})

const search = (q: string) => userEvent.type(screen.getByPlaceholderText('Search nodes…'), q)
const libraryGroup = () => screen.getByText('library').closest('.library-group') as HTMLElement
const texts = (root: Element, selector: string) => [...root.querySelectorAll(selector)].map((e) => e.textContent)

describe('palette library tree', () => {
  beforeEach(() =>
    useWorkflow.setState({
      registry: [
        t('text', 'Text', 'context'),
        reg('abuse-summary', 4, 'abuse-report', 'daily-summary', 'Sums up the day, older'),
        reg('abuse-summary', 5, 'abuse-report', 'daily-summary', 'Sums up the day'),
        reg('abuse-cleanup', 1, 'abuse-report', 'cleanup'),
        reg('pdf-text', 2, 'text-extract', 'pdf'),
      ],
    }),
  )

  it('shows no library node until you search, only how many there are', () => {
    render(<Library />)
    expect(screen.getByText('Text')).toBeInTheDocument()
    expect(libraryGroup().querySelectorAll('.library-item')).toHaveLength(0)
    expect(libraryGroup().querySelectorAll('details')).toHaveLength(0)
    expect(within(libraryGroup()).getByText('Type to search 4 library nodes')).toBeInTheDocument()
  })

  it('a search lists matching families collapsed, with readable names', async () => {
    render(<Library />)
    await search('abuse')
    expect(texts(libraryGroup(), '.library-tree-family > summary')).toEqual(['Abuse Report'])
    const family = libraryGroup().querySelector('.library-tree-family') as HTMLDetailsElement
    expect(family).not.toHaveAttribute('open')
    expect(texts(family, '.library-tree-variant > summary')).toEqual(['Cleanup', 'Daily Summary'])
    for (const v of family.querySelectorAll('.library-tree-variant')) expect(v).not.toHaveAttribute('open')
    expect(libraryGroup().textContent).not.toContain('[')
  })

  it('a variant holds its versions, newest first, each with its own description on hover', async () => {
    render(<Library />)
    await search('daily')
    expect(texts(libraryGroup(), '.library-tree-variant > summary')).toEqual(['Daily Summary'])
    const items = [...libraryGroup().querySelectorAll('.library-item')]
    expect(items.map((e) => e.textContent)).toEqual(['v5', 'v4'])
    expect(items.map((e) => e.getAttribute('title'))).toEqual(['Sums up the day', 'Sums up the day, older'])
  })

  it('a family match shows every variant, a variant match only that variant', async () => {
    render(<Library />)
    await search('abuse report')
    expect(texts(libraryGroup(), '.library-tree-variant > summary')).toEqual(['Cleanup', 'Daily Summary'])
    await userEvent.clear(screen.getByPlaceholderText('Search nodes…'))
    await search('cleanup')
    expect(texts(libraryGroup(), '.library-tree-family > summary')).toEqual(['Abuse Report'])
    expect(texts(libraryGroup(), '.library-tree-variant > summary')).toEqual(['Cleanup'])
  })

  it('search still finds a node by its bracket name or its title', async () => {
    render(<Library />)
    await search('extract[[pdf][[v2') // user-event types [[ as [
    expect(texts(libraryGroup(), '.library-tree-family > summary')).toEqual(['Text Extract'])
    await userEvent.clear(screen.getByPlaceholderText('Search nodes…'))
    await search('pdf-text')
    expect(texts(libraryGroup(), '.library-tree-variant > summary')).toEqual(['Pdf'])
  })

  it('orders families by name', async () => {
    render(<Library />)
    await search('e')
    expect(texts(libraryGroup(), '.library-tree-family > summary')).toEqual(['Abuse Report', 'Text Extract'])
  })

  it('a library node with no family stands under its own name', async () => {
    useWorkflow.setState({ registry: [lib(1), lib(3)] })
    render(<Library />)
    await search('shout')
    expect(texts(libraryGroup(), '.library-tree-family > summary')).toEqual(['Shout'])
    expect(texts(libraryGroup(), '.library-tree-variant > summary')).toEqual(['Shout'])
    expect(texts(libraryGroup(), '.library-item')).toEqual(['v3', 'v1'])
  })

  it('drags a library version by its type key', async () => {
    render(<Library />)
    await search('daily')
    const item = screen.getByText('v5').closest('.library-item')!
    const data: Record<string, string> = {}
    const dataTransfer = { setData: (k: string, v: string) => (data[k] = v), effectAllowed: '' }
    item.dispatchEvent(Object.assign(new Event('dragstart', { bubbles: true }), { dataTransfer }))
    expect(data['application/harness-node']).toBe('lib:abuse-summary@5')
  })

  it('opens the library view from a button', async () => {
    render(<Library />)
    await userEvent.click(screen.getByRole('button', { name: 'Library…' }))
    expect(screen.getByRole('dialog', { name: 'Node library' })).toBeInTheDocument()
  })
})

describe('palette section order', () => {
  it('puts output, agent and io above the library, which comes last', () => {
    useWorkflow.setState({
      registry: [lib(1), t('store', 'Storage', 'io'), t('step', 'Agent step', 'agent'), t('show', 'Display', 'output'), t('if', 'If', 'control')],
    })
    render(<Library />)
    expect(texts(document.body, '.library-family')).toEqual(['control', 'output', 'agent', 'io', 'library'])
  })
})

describe('palette media family', () => {
  it('lists a media node in its own group, between external and control', () => {
    useWorkflow.setState({ registry: [t('video_render', 'Video render', 'media'), t('http', 'HTTP', 'external'), t('if', 'If', 'control')] })
    render(<Library />)
    const heads = [...document.querySelectorAll('.library-family')].map((e) => e.textContent)
    expect(heads).toEqual(['external', 'media', 'control'])
  })
})

describe('palette and boxes', () => {
  it('never lists the built-in group: a box is only made with Group', () => {
    useWorkflow.setState({ registry: [t('text', 'Text', 'context'), t('group', 'Group', 'box')] })
    render(<Library />)
    expect(screen.getByText('Text')).toBeInTheDocument()
    expect(screen.queryByText('Group')).toBeNull()
    expect(screen.queryByText('box')).toBeNull()
  })
})
