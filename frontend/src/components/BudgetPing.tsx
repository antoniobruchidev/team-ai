import { useState } from 'react'
import { ApiError, api } from '../api/client'
import { useRun } from '../store/run'
import { fmtMoney } from './runpanel/format'

/** The bar a run's budget ping shows on the run panel: keep running or stop the run. */
export default function BudgetPing() {
  const ping = useRun((s) => s.budgetPing)
  const runId = useRun((s) => s.run?.id)
  const clear = useRun((s) => s.clearBudgetPing)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  if (!ping || !runId) return null

  const answer = async (keep: boolean) => {
    setBusy(true)
    setError(null)
    try {
      await api.answerBudget(runId, ping.id, keep)
      clear()
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) clear() // answered elsewhere, or the run ended
      else setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="budget-ping" role="group" aria-label="Budget reached">
      <span>
        This run reached its budget of {fmtMoney(ping.budget_usd)} (spent {fmtMoney(ping.spent)}).
      </span>
      <button type="button" disabled={busy} onClick={() => void answer(true)}>
        Keep running
      </button>
      <button type="button" className="danger" disabled={busy} onClick={() => void answer(false)}>
        Stop run
      </button>
      {error && (
        <span className="budget-ping-error" role="alert">
          {error}
        </span>
      )}
    </div>
  )
}
