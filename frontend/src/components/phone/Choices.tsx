import { useEffect, useRef, useState } from 'react'
import { api } from '../../api/client'
import type { MenuChoice } from './menu'

const UNLOCK_MS = 1500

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
  // Locked while a key is in flight, and after it succeeds until the menu on screen changes,
  // so a second tap cannot answer whatever prompt comes next.
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const inFlight = useRef(false)

  const [sentOk, setSentOk] = useState(false)
  const [seen, setSeen] = useState(choices)
  if (seen !== choices) {
    setSeen(choices)
    setSentOk(false)
    setBusy(false)
    setError('')
  }

  // The same menu can come back unchanged (the same question asked twice), so the lock times out.
  useEffect(() => {
    if (!sentOk) return
    const id = setTimeout(() => {
      setSentOk(false)
      setBusy(false)
    }, UNLOCK_MS)
    return () => clearTimeout(id)
  }, [sentOk])

  const press = async (key: string) => {
    if (inFlight.current || busy) return
    inFlight.current = true
    setBusy(true)
    setError('')
    try {
      await api.sendKey(slug, key)
      setSentOk(true)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
      setBusy(false)
    } finally {
      inFlight.current = false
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
