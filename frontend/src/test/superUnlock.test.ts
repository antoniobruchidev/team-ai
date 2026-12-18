import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api } from '../api/client'
import { superTerminalSocketUrl } from '../api/ws'
import { useShell } from '../store/shell'

const sent = vi.fn(async (_url: string, _init?: RequestInit) => new Response('{}', { status: 200 }))
const unlockOf = (call: number) =>
  (sent.mock.calls[call]![1]?.headers as Record<string, string> | undefined)?.['X-Shell-Unlock']

beforeEach(() => {
  sent.mockClear()
  vi.stubGlobal('fetch', sent)
})
afterEach(() => {
  vi.unstubAllGlobals()
  useShell.setState({ unlock: null })
})

it('starting the super-operator and letting the dogs out carry the shell unlock; the rest does not', async () => {
  useShell.setState({ unlock: 'tok-1' })
  await api.startSuper()
  await api.setDogs(true)
  await api.setDogs(false)
  await api.stopSuper()
  await api.superStatus() // polled: carrying the unlock would keep it alive for ever
  expect([0, 1, 2, 3, 4].map(unlockOf)).toEqual(['tok-1', 'tok-1', undefined, undefined, undefined])
})

it('asks to type in the terminal only with an unlock', () => {
  expect(superTerminalSocketUrl()).toMatch(/\/ws\/super\/terminal$/)
  expect(superTerminalSocketUrl('a b')).toMatch(/\/ws\/super\/terminal\?type=1&unlock=a%20b$/)
})
