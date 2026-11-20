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

describe('palette library family', () => {
  it('lists the latest version of each library node and puts older ones under a disclosure', () => {
    render(<Library />)
    const group = screen.getByText('library').closest('.library-group') as HTMLElement
    const items = [...group.querySelectorAll('.library-item')].filter((e) => !e.closest('details')).map((e) => e.textContent)
    expect(items).toEqual(['Other v1', 'Shout v3'])
    const older = within(group).getByText('Older versions of Shout')
    expect(older.closest('details')).not.toHaveAttribute('open')
    const olderItems = [...older.closest('details')!.querySelectorAll('.library-item')].map((e) => e.textContent)
    expect(olderItems).toEqual(['Shout v2', 'Shout v1'])
  })

  it('keeps the true latest version as the headline while searching', async () => {
    useWorkflow.setState({
      registry: [{ ...lib(1), title: 'Bark' }, { ...lib(2), title: 'Yell' }],
    })
    render(<Library />)
    await userEvent.type(screen.getByPlaceholderText('Search nodes…'), 'bark')
    const group = screen.getByText('library').closest('.library-group') as HTMLElement
    const items = [...group.querySelectorAll('.library-item')].filter((e) => !e.closest('details')).map((e) => e.textContent)
    expect(items).toEqual(['Yell v2'])
  })

  it('drags a library version by its type key', () => {
    render(<Library />)
    const item = screen.getByText('Shout v3').closest('.library-item')!
    const data: Record<string, string> = {}
    const dataTransfer = { setData: (k: string, v: string) => (data[k] = v), effectAllowed: '' }
    item.dispatchEvent(Object.assign(new Event('dragstart', { bubbles: true }), { dataTransfer }))
    expect(data['application/harness-node']).toBe('lib:shout@3')
  })

  it('opens the library view from a button', async () => {
    render(<Library />)
    await userEvent.click(screen.getByRole('button', { name: 'Library…' }))
    expect(screen.getByRole('dialog', { name: 'Node library' })).toBeInTheDocument()
  })
})

const reg = (name: string, version: number, family: string | null, variant: string | null) =>
  t(`lib:${name}@${version}`, name, 'library', {
    name, version, effect: 'read', secrets: [], packages: [], family, variant,
    registry_name: `${family ?? 'unsorted'}[${variant ?? name}][v${version}]`,
  })

describe('palette registry families', () => {
  const setup = () =>
    useWorkflow.setState({
      registry: [
        reg('flux2-ref', 3, null, null),
        reg('tp-local', 2, 'template-picker', 'local'),
        reg('tp-runpod', 8, 'template-picker', 'runpod'),
        reg('tp-runpod', 7, 'template-picker', 'runpod'),
      ],
    })

  it('groups library nodes by registry family then variant', () => {
    setup()
    render(<Library />)
    const group = screen.getByText('library').closest('.library-group') as HTMLElement
    expect([...group.querySelectorAll('.library-subfamily')].map((e) => e.textContent)).toEqual(['template-picker', 'unsorted'])
    const items = [...group.querySelectorAll('.library-item')].filter((e) => !e.closest('details')).map((e) => e.textContent)
    expect(items).toEqual(['template-picker[local][v2]', 'template-picker[runpod][v8]', 'unsorted[flux2-ref][v3]'])
    expect(group.querySelector('details .library-item')?.textContent).toBe('template-picker[runpod][v7]')
  })

  it('orders named families alphabetically, unsorted last', () => {
    useWorkflow.setState({
      registry: [
        reg('zeta-one', 1, 'zeta', 'one'),
        reg('loose', 1, null, null),
        reg('alpha-one', 1, 'alpha', 'one'),
      ],
    })
    render(<Library />)
    const group = screen.getByText('library').closest('.library-group') as HTMLElement
    expect([...group.querySelectorAll('.library-subfamily')].map((e) => e.textContent)).toEqual(['alpha', 'zeta', 'unsorted'])
  })

  it('search matches a registry name', async () => {
    setup()
    render(<Library />)
    await userEvent.type(screen.getByPlaceholderText('Search nodes…'), 'runpod]')
    const group = screen.getByText('library').closest('.library-group') as HTMLElement
    const items = [...group.querySelectorAll('.library-item')].filter((e) => !e.closest('details')).map((e) => e.textContent)
    expect(items).toEqual(['template-picker[runpod][v8]'])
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
