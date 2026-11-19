import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: {
      services: vi.fn(),
      putLocalService: vi.fn(),
      deleteLocalService: vi.fn(),
      putLocalKey: vi.fn(),
      deleteLocalKey: vi.fn(),
      putLocalTestKey: vi.fn(),
      deleteLocalTestKey: vi.fn(),
    },
  }
})

import { api } from '../api/client'
import { LocalServicesSection, parseSettings } from '../components/settings/LocalServicesSection'
import { useServices } from '../store/services'
import type { LocalServiceEntry, ServicesResponse } from '../types'

const local = (over: Partial<LocalServiceEntry> & { id: string }): LocalServiceEntry => ({
  title: over.id,
  address: '127.0.0.1:6379',
  note: '',
  settings: {},
  key: null,
  test_settings: {},
  test_key: null,
  tests: 'key',
  host: '127.0.0.1',
  port: 6379,
  where: 'this machine',
  key_state: 'not_needed',
  test_key_state: 'not_needed',
  test_problem: null,
  run_problem: null,
  ...over,
})
const payload = (locals: LocalServiceEntry[]): ServicesResponse => ({
  providers: [],
  services: [],
  local_services: locals,
  errors: [],
})
const seed = (locals: LocalServiceEntry[]) => {
  vi.mocked(api.services).mockResolvedValue(payload(locals))
  useServices.setState({ data: payload(locals), error: null })
}

beforeEach(() => {
  for (const fn of Object.values(api)) (fn as ReturnType<typeof vi.fn>).mockReset()
})
afterEach(cleanup)

describe('parseSettings', () => {
  it('reads name=value lines', () => {
    expect(parseSettings('db=5\nssl=true\nname=x')).toEqual({ db: 5, ssl: true, name: 'x' })
  })
  it('turns false into a boolean and skips blank lines', () => {
    expect(parseSettings('a=false\n\n')).toEqual({ a: false })
  })
  it('throws on a line without =', () => {
    expect(() => parseSettings('oops')).toThrow()
  })
  it('turns negative integers and decimals into numbers', () => {
    expect(parseSettings('db=-5\nratio=1.5\nlow=-0.25\nver=1.2.3\nname=-x')).toEqual({
      db: -5, ratio: 1.5, low: -0.25, ver: '1.2.3', name: '-x',
    })
  })
  it('throws on a name given twice', () => {
    expect(() => parseSettings('db=1\ndb=2')).toThrow('db is given twice')
  })
})

describe('LocalServicesSection', () => {
  it('shows an entry with where, note and its problems', () => {
    seed([
      local({
        id: 'redis',
        title: 'Redis',
        note: 'a cache',
        test_problem: 'redis has no test key: add one in Settings → Services, or mark it open',
        run_problem: 'add a key for redis in Settings → Services',
      }),
    ])
    render(<LocalServicesSection />)
    expect(screen.getByText(/Redis/)).toBeInTheDocument()
    expect(screen.getByText(/127\.0\.0\.1:6379/)).toBeInTheDocument()
    expect(screen.getByText(/this machine/)).toBeInTheDocument()
    expect(screen.getByText('a cache')).toBeInTheDocument()
    expect(screen.getByText(/Tests: redis has no test key: add one in Settings → Services, or mark it open/)).toBeInTheDocument()
    expect(screen.getByText('add a key for redis in Settings → Services')).toBeInTheDocument()
  })

  it('shows Tests: ready when there is no problem', () => {
    seed([local({ id: 'redis' })])
    render(<LocalServicesSection />)
    expect(screen.getByText('Tests: ready')).toBeInTheDocument()
  })

  it('sends tests: open when the box is ticked', async () => {
    seed([])
    vi.mocked(api.putLocalService).mockResolvedValue(payload([]))
    render(<LocalServicesSection />)
    await userEvent.click(screen.getByRole('button', { name: '+ Local service' }))
    await userEvent.type(screen.getByLabelText('Id'), 'redis')
    await userEvent.type(screen.getByLabelText('Address'), '127.0.0.1:6379')
    await userEvent.click(screen.getByLabelText('Nothing to protect: tests need no key'))
    await userEvent.click(screen.getByRole('button', { name: 'Save local service' }))
    expect(api.putLocalService).toHaveBeenCalledWith(
      'redis',
      expect.objectContaining({ address: '127.0.0.1:6379', tests: 'open', create: true, settings: {}, test_settings: {} }),
    )
  })

  it('does not send a form with a settings line lacking =', async () => {
    seed([])
    render(<LocalServicesSection />)
    await userEvent.click(screen.getByRole('button', { name: '+ Local service' }))
    await userEvent.type(screen.getByLabelText('Id'), 'redis')
    await userEvent.type(screen.getByLabelText('Address'), '127.0.0.1:6379')
    await userEvent.type(screen.getByLabelText('Settings'), 'oops')
    await userEvent.click(screen.getByRole('button', { name: 'Save local service' }))
    expect(api.putLocalService).not.toHaveBeenCalled()
    expect(screen.getByRole('alert')).toHaveTextContent(/oops/)
  })

  it('shows a name given twice under its field and does not send the form', async () => {
    seed([])
    render(<LocalServicesSection />)
    await userEvent.click(screen.getByRole('button', { name: '+ Local service' }))
    await userEvent.type(screen.getByLabelText('Id'), 'redis')
    await userEvent.type(screen.getByLabelText('Address'), '127.0.0.1:6379')
    await userEvent.type(screen.getByLabelText('Test settings'), 'db=1{enter}db=2')
    await userEvent.click(screen.getByRole('button', { name: 'Save local service' }))
    expect(api.putLocalService).not.toHaveBeenCalled()
    expect(screen.getByRole('alert')).toHaveTextContent('db is given twice')
  })

  it('sends a typed test key value and never shows it again', async () => {
    const entry = local({ id: 'redis', test_key: 'REDIS_TEST', test_key_state: 'none' })
    seed([entry])
    vi.mocked(api.putLocalTestKey).mockResolvedValue(
      payload([{ ...entry, test_key_state: 'set' }]),
    )
    render(<LocalServicesSection />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit redis' }))
    await userEvent.type(screen.getByLabelText('Test key value'), 's3cret-value')
    await userEvent.click(screen.getByRole('button', { name: 'Save test key' }))
    expect(api.putLocalTestKey).toHaveBeenCalledWith('redis', 's3cret-value')
    expect(screen.getByLabelText('Test key value')).toHaveValue('')
    expect(document.body.textContent).not.toContain('s3cret-value')
    expect(screen.getByLabelText('Test key value')).toHaveAttribute('placeholder', 'key set · paste to replace')
  })

  it('disables the key value fields while the typed name differs from the saved one', async () => {
    seed([local({ id: 'redis', key: 'REDIS_PW', key_state: 'set', test_key: 'REDIS_TEST', test_key_state: 'set' })])
    render(<LocalServicesSection />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit redis' }))
    expect(screen.getByLabelText('Key value')).toBeEnabled()
    await userEvent.clear(screen.getByLabelText('Key name'))
    await userEvent.type(screen.getByLabelText('Key name'), 'OTHER_PW')
    await userEvent.clear(screen.getByLabelText('Test key name'))
    await userEvent.type(screen.getByLabelText('Test key name'), 'OTHER_TEST')
    expect(screen.getByLabelText('Key value')).toBeDisabled()
    expect(screen.getByLabelText('Test key value')).toBeDisabled()
    expect(screen.getAllByText("Save to set this key's value")).toHaveLength(2)
    expect(api.putLocalKey).not.toHaveBeenCalled()
    expect(api.putLocalTestKey).not.toHaveBeenCalled()
  })
})
