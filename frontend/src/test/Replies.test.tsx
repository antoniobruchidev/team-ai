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

const now = () => Date.now() / 1000
const reply = (id: number, text: string, notable = true, at = now() - 42): OperatorReply => ({ id, at, text, notable, causes: [] })

function Host({ slug = 'wf' }: { slug?: string }) {
  const [slot, setSlot] = useState<HTMLElement | null>(null)
  return (
    <>
      <Replies slug={slug} slot={slot} onListening={() => {}} />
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
    await userEvent.click(screen.getByRole('button', { name: /Listen/ }))
    expect(synth.cancel).toHaveBeenCalled()
    expect(spoken.map((u) => u.text)).toEqual(['Hello there.'])
    expect(spoken[0].lang).toBe('en-US')
    expect(screen.getByText(/🔊 "Hello there\."/)).toBeTruthy()
    finish()
    expect(spoken.map((u) => u.text)).toEqual(['Hello there.', 'Second one.'])
  })

  it('test_continue_after_code_pause', async () => {
    await show([reply(1, 'Intro.\n\n```\nx\n```\n\nOutro.')])
    await userEvent.click(screen.getByRole('button', { name: /Listen/ }))
    finish() // Intro.
    expect(spoken[spoken.length - 1].text).toBe('See code block 1.')
    finish()
    expect(spoken).toHaveLength(2)
    await userEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(spoken[spoken.length - 1].text).toBe('Outro.')
  })

  it('test_close_marks_heard', async () => {
    await show([reply(7, 'Hi.', true, 5)])
    await userEvent.click(screen.getByRole('button', { name: /Listen/ }))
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
    await userEvent.click(screen.getByRole('button', { name: /Listen/ }))
    synth.cancel.mockClear()
    rerender(<Host slug="b" />)
    await act(async () => {})
    expect(synth.cancel).toHaveBeenCalled()
    expect(spy).toHaveBeenCalledWith('b')
    expect(screen.getByRole('button', { name: /Listen/ })).toBeTruthy()
  })
})
