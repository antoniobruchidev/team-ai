import { useState } from 'react'

export const PRICE_ERR = 'Enter a number of dollars per 1M tokens, 0 or more; leave it empty for none.'
/** For a price that is not per token: a service's, or a model's per image or per second. */
export const DOLLARS_ERR = 'Enter a number of dollars, 0 or more; leave it empty for none.'

/**
 * A USD-per-1M-tokens field. It commits on Enter and on blur: empty commits null,
 * and a mistyped, negative or non-finite value commits nothing and shows the message.
 */
export function PriceInput({
  value,
  onCommit,
  label,
  onValidity,
  disabled,
  errText = PRICE_ERR,
}: {
  value: number | null
  onCommit: (v: number | null) => void
  label: string
  /** Told whenever the field turns bad or good, so a Save can wait for it. */
  onValidity?: (bad: boolean) => void
  disabled?: boolean
  /** What a bad value says; the default speaks of dollars per 1M tokens. */
  errText?: string
}) {
  const [draft, setDraft] = useState(value === null ? '' : String(value))
  const [bad, setBad] = useState(false)

  const flag = (b: boolean) => {
    setBad(b)
    onValidity?.(b)
  }
  const commit = (el: HTMLInputElement) => {
    // A number input reports '' for text it cannot parse: a bad value, not an emptied field.
    const unparsable = el.validity?.badInput === true
    const next = draft.trim() === '' && !unparsable ? null : Number(draft)
    if (unparsable || (next !== null && !(Number.isFinite(next) && next >= 0))) return flag(true)
    flag(false)
    onCommit(next)
  }

  return (
    <span className="settings-price">
      <input
        type="number"
        step="any"
        inputMode="decimal"
        aria-label={label}
        disabled={disabled}
        aria-invalid={bad || undefined}
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={(e) => commit(e.currentTarget)}
        onKeyDown={(e) => {
          if (e.key === 'Enter') commit(e.currentTarget)
        }}
      />
      {bad && <span className="settings-err">{errText}</span>}
    </span>
  )
}
