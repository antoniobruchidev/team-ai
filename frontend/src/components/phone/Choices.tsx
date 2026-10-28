import { useState } from 'react'
import { api } from '../../api/client'
import type { MenuChoice } from './menu'

/** The footer for a menu on the operator's screen: one button per choice, Esc, and Say it. */
export default function Choices({
  slug,
  choices,
  onSayIt,
}: {
  slug: string
  choices: MenuChoice[]
  onSayIt: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const press = async (key: string) => {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      await api.sendKey(slug, key)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      {error && <div className="opnode-error">{error}</div>}
      <div className="choices">
        {choices.map((c) => (
          <button key={c.key} type="button" className="choice" disabled={busy} onClick={() => void press(c.key)}>
            <b>{c.key}</b>
            {c.label}
          </button>
        ))}
      </div>
      <div className="rec-btns">
        <button type="button" disabled={busy} onClick={() => void press('esc')}>
          Esc
        </button>
        <button type="button" disabled={busy} onClick={onSayIt}>
          🎙 Say it
        </button>
      </div>
    </>
  )
}
