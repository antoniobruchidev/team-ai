import { useState } from 'react'
import { act, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api, type OperatorReply } from '../api/client'
import Replies from '../components/phone/Replies'

class FakeSocket {
  static instances: FakeSocket[] = []
  static OPEN = 1
  readyState = 1
  onopen: (() => void) | null = null
  onmessage: ((m: { data: unknown }) => void) | null = null
  onclose: (() => void) | null = null
  send = vi.fn()
  close = vi.fn()
  url: string
  constructor(url: string) {
    this.url = url
    FakeSocket.instances.push(this)
  }
}

class FakeUtterance {
  onend: (() => void) | null = null
  onerror: (() => void) | null = null
  lang = ''
  voice: unknown = null
  text: string
  constructor(text: string) {
    this.text = text
  }
}
const spoken: FakeUtterance[] = []
const synth = {
  speak: vi.fn((u: FakeUtterance) => spoken.push(u)),
  cancel: vi.fn(),
  getVoices: vi.fn(() => []),
}
const finish = () => act(() => spoken[spoken.length - 1].onend?.())
/** speak() is deferred one tick after cancel(). */
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 5)) })
const tap = async (name: RegExp | string) => {
  await userEvent.click(screen.getByRole('button', { name }))
  await flush()
}

const now = () => Date.now() / 1000
const reply = (id: number, text: string, notable = true, at = now() - 42): OperatorReply => ({ id, at, text, notable, causes: [] })

function Host({ slug = 'wf', disabled = false }: { slug?: string; disabled?: boolean }) {
  const [slot, setSlot] = useState<HTMLElement | null>(null)
  return (
    <>
      <Replies slug={slug} slot={slot} disabled={disabled} onListening={() => {}} />
      <div ref={setSlot} />
    </>
  )
}

beforeEach(() => {
  FakeSocket.instances = []
  spoken.length = 0
  synth.speak.mockClear()
  synth.cancel.mockClear()
  localStorage.clear()
  vi.stubGlobal('WebSocket', FakeSocket)
  vi.stubGlobal('speechSynthesis', synth)
  vi.stubGlobal('SpeechSynthesisUtterance', FakeUtterance)
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

async function show(rows: OperatorReply[]) {
  vi.spyOn(api, 'replies').mockResolvedValue(rows)
  render(<Host />)
  await act(async () => {})
}

describe('Replies', () => {
  it('test_banner_for_unheard_notable_only', async () => {
    localStorage.setItem('harness.heard.wf', JSON.stringify(['2:1']))
    await show([reply(1, 'a', false), reply(2, 'b', true, 1)])
    expect(screen.queryByText(/New reply/)).toBeNull()
  })

  it('shows the newest notable unheard reply with its age', async () => {
    await show([reply(1, 'a'), reply(2, 'b', false)])
    expect(screen.getByText(/New reply · 4\d s/)).toBeTruthy()
    expect(screen.getByRole('button', { name: /Listen/ })).toBeTruthy()
  })

  it('test_listen_starts_only_on_tap', async () => {
    await show([reply(1, 'Hello there. Second one.')])
    expect(synth.speak).not.toHaveBeenCalled()
    await tap(/Listen/)
    expect(synth.cancel).toHaveBeenCalled()
    expect(spoken.map((u) => u.text)).toEqual(['Hello there.'])
    expect(spoken[0].lang).toBe('en-US')
    expect(screen.getByText(/🔊 "Hello there\."/)).toBeTruthy()
    finish()
    expect(spoken.map((u) => u.text)).toEqual(['Hello there.', 'Second one.'])
  })

  it('test_continue_after_code_pause', async () => {
    await show([reply(1, 'Intro.\n\n```\nx\n```\n\nOutro.')])
    await tap(/Listen/)
    finish() // Intro.
    await flush()
    expect(spoken[spoken.length - 1].text).toBe('See code block 1.')
    finish()
    await flush()
    expect(spoken).toHaveLength(2)
    await tap('Continue')
    expect(spoken[spoken.length - 1].text).toBe('Outro.')
  })

  it('test_close_marks_heard', async () => {
    await show([reply(7, 'Hi.', true, 5)])
    await tap(/Listen/)
    await userEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(screen.queryByText(/New reply/)).toBeNull()
    expect(JSON.parse(localStorage.getItem('harness.heard.wf') ?? '[]')).toEqual(['7:5'])
  })

  it('test_live_reply_shows_banner', async () => {
    await show([])
    expect(screen.queryByText(/New reply/)).toBeNull()
    act(() => {
      FakeSocket.instances[0].onmessage?.({ data: JSON.stringify({ type: 'operator_reply', reply: reply(3, 'live') }) })
    })
    expect(screen.getByText(/New reply/)).toBeTruthy()
  })

  it('refetches when the slug changes and stops speech', async () => {
    const spy = vi.spyOn(api, 'replies').mockResolvedValue([reply(1, 'Hi.')])
    const { rerender } = render(<Host slug="a" />)
    await act(async () => {})
    await tap(/Listen/)
    synth.cancel.mockClear()
    rerender(<Host slug="b" />)
    await act(async () => {})
    expect(synth.cancel).toHaveBeenCalled()
    expect(spy).toHaveBeenCalledWith('b')
    expect(screen.getByRole('button', { name: /Listen/ })).toBeTruthy()
  })

  it('disables Listen while the recorder is busy', async () => {
    vi.spyOn(api, 'replies').mockResolvedValue([reply(1, 'Hi.')])
    render(<Host disabled />)
    await act(async () => {})
    const b = screen.getByRole('button', { name: /Listen/ }) as HTMLButtonElement
    expect(b.disabled).toBe(true)
    await userEvent.click(b)
    await flush()
    expect(synth.speak).not.toHaveBeenCalled()
  })

  it('shows no banner for older unheard replies after the newest is closed', async () => {
    await show([reply(1, 'old'), reply(2, 'new')])
    await tap(/Listen/)
    await tap('Close')
    expect(screen.queryByText(/New reply/)).toBeNull()
  })

  it('a speech error stops playback, keeps the banner and does not mark heard', async () => {
    await show([reply(1, 'Hi there.')])
    await tap(/Listen/)
    act(() => spoken[0].onerror?.())
    expect(screen.getByText(/Couldn't play the reply/)).toBeTruthy()
    expect(screen.getByRole('button', { name: /Listen/ })).toBeTruthy()
    expect(localStorage.getItem('harness.heard.wf')).toBeNull()
  })

  it('clears the failure note when a newer reply arrives', async () => {
    await show([reply(1, 'Hi there.')])
    await tap(/Listen/)
    act(() => spoken[0].onerror?.())
    expect(screen.getByText(/Couldn't play the reply/)).toBeTruthy()
    act(() => FakeSocket.instances[0].onmessage?.({ data: JSON.stringify({ type: 'operator_reply', reply: reply(2, 'Fresh.', true, now()) }) }))
    expect(screen.queryByText(/Couldn't play the reply/)).toBeNull()
    expect(screen.getByText(/New reply/)).toBeTruthy()
  })

  it('says live replies stopped when the socket gives up', async () => {
    vi.useFakeTimers()
    vi.spyOn(api, 'replies').mockResolvedValue([])
    render(<Host />)
    await act(async () => {})
    for (let i = 0; i < 30; i++) {
      act(() => {
        FakeSocket.instances[FakeSocket.instances.length - 1].onclose?.()
        vi.advanceTimersByTime(40000)
      })
    }
    expect(screen.getByText(/live replies stopped — reload/)).toBeTruthy()
  })

  it('offers Close and a disabled Listen when the browser has no voice', async () => {
    vi.stubGlobal('speechSynthesis', undefined)
    await show([reply(1, 'Hi there.')])
    expect(screen.getByRole('button', { name: /Listen/ }).hasAttribute('disabled')).toBe(true)
    expect(screen.getByText('no voice on this browser')).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(screen.queryByText(/New reply/)).toBeNull()
    expect(localStorage.getItem('harness.heard.wf')).toContain('1:')
  })

  it('a stale onend after Close or Skip starts nothing', async () => {
    await show([reply(1, 'One. Two.\n\n```\nx\n```')])
    await tap(/Listen/)
    const first = spoken[0]
    await tap('Skip')
    const n = spoken.length
    act(() => first.onend?.())
    await flush()
    expect(spoken).toHaveLength(n)
    expect(spoken[n - 1].text).toBe('See code block 1.')
    const cur = spoken[n - 1]
    await tap('Close')
    act(() => cur.onend?.())
    await flush()
    expect(spoken).toHaveLength(n)
  })

  it('Replay restarts from the first part', async () => {
    await show([reply(1, 'One.\n\n```\nx\n```\n\nTwo.')])
    await tap(/Listen/)
    finish()
    await flush()
    await tap(/Replay/)
    expect(spoken[spoken.length - 1].text).toBe('One.')
  })

  it('Skip moves to the next part', async () => {
    await show([reply(1, 'One.\n\n```\nx\n```\n\nTwo.')])
    await tap(/Listen/)
    await tap('Skip')
    expect(spoken[spoken.length - 1].text).toBe('See code block 1.')
  })

  it('prefers an en-US voice, then any English one', async () => {
    const gb = { lang: 'en-GB' }, us = { lang: 'en-US' }
    synth.getVoices.mockReturnValue([gb, us] as never)
    await show([reply(1, 'Hi.')])
    await tap(/Listen/)
    expect(spoken[0].voice).toBe(us)
    synth.getVoices.mockReturnValue([])
  })
})
