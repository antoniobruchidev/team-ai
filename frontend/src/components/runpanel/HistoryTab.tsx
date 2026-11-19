import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../../api/client'
import { useLimits } from '../../store/limits'
import { useRun } from '../../store/run'
import { useWorkflow } from '../../store/workflow'
import type { RunSummary } from '../../types'
import { fmtMoney, fmtSpan, shortId } from './format'

const PAGE = 50

const message = (e: unknown) => (e instanceof Error ? e.message : String(e))
const amount = (v: number | null | undefined) => (v === null || v === undefined ? '' : String(v))

/** The budget and ceiling of this workflow; an empty field means no limit. */
function LimitsEditor({ slug }: { slug: string }) {
  const limits = useLimits((s) => (s.slug === slug ? s.limits : null))
  const [budget, setBudget] = useState('')
  const [ceiling, setCeiling] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    void useLimits.getState().load(slug)
  }, [slug])
  useEffect(() => {
    setBudget(amount(limits?.budget_usd))
    setCeiling(amount(limits?.ceiling_usd))
  }, [limits])

  const parse = (v: string) => (v.trim() === '' ? null : Number(v))
  const save = async () => {
    const b = parse(budget)
    const c = parse(ceiling)
    if ((b !== null && !Number.isFinite(b)) || (c !== null && !Number.isFinite(c))) {
      setError('a limit must be a number')
      return
    }
    setSaving(true)
    setError(null)
    try {
      useLimits.getState().set(slug, await api.setWorkflowLimits(slug, b, c))
    } catch (e) {
      setError(message(e)) // a 422 detail is the reason itself
    } finally {
      setSaving(false)
    }
  }

  return (
    <form
      className="limits-editor"
      onSubmit={(e) => {
        e.preventDefault()
        void save()
      }}
    >
      <label>
        Budget $
        <input type="number" min="0" step="any" value={budget} onChange={(e) => setBudget(e.target.value)} />
      </label>
      <label>
        Ceiling $
        <input type="number" min="0" step="any" value={ceiling} onChange={(e) => setCeiling(e.target.value)} />
      </label>
      <button type="submit" disabled={saving}>
        Save
      </button>
      {error && (
        <span className="limits-error" role="alert">
          {error}
        </span>
      )}
    </form>
  )
}

function resultOf(r: RunSummary): string {
  if (r.status === 'stopped') return r.stop_reason || 'stopped'
  if (r.status === 'waiting' || r.status === 'paused') return 'running'
  return r.status
}

/** Keyed by the workflow: switching starts a fresh history, and a page still loading for the
 * workflow left behind lands nowhere. */
export default function HistoryTab() {
  const slug = useWorkflow((s) => s.workflow?.slug)
  if (!slug) return null
  return <RunHistory key={slug} slug={slug} />
}

function RunHistory({ slug }: { slug: string }) {
  const [rows, setRows] = useState<RunSummary[]>([])
  const [more, setMore] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const loading = useRef(false)
  const alive = useRef(true)
  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [])

  const page = useCallback(
    async (s: string, before?: number, beforeId?: string) => {
      if (loading.current) return
      loading.current = true
      try {
        const got = await api.runsPage(s, before, beforeId)
        if (!alive.current) return
        setRows((prev) => (before === undefined ? got : [...prev, ...got]))
        setMore(got.length >= PAGE)
        setError(null)
      } catch (e) {
        if (alive.current) setError(`Failed to load runs: ${message(e)}`)
      } finally {
        loading.current = false
      }
    },
    [],
  )

  useEffect(() => {
    void page(slug)
  }, [slug, page])

  const oldest = rows.length ? rows[rows.length - 1] : undefined

  return (
    <div className="history-tab">
      <LimitsEditor slug={slug} />
      {error && <div className="limits-error" role="alert">{error}</div>}
      <table className="history-table">
        <thead>
          <tr>
            <th>Started</th>
            <th>Cost</th>
            <th>Duration</th>
            <th>Result</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr
              key={r.id}
              data-testid={`hist-${r.id}`}
              title={`run #${shortId(r.id)}`}
              onClick={() => void useRun.getState().attach(r.id)}
            >
              <td>
                {new Date(r.started_at * 1000).toLocaleString()}
                {r.kind === 'test' && <span className="history-chip">test</span>}
              </td>
              <td>
                <span>{fmtMoney(r.cost)}</span>
                {r.cost_pending && <span className="history-estimate"> estimate</span>}
              </td>
              <td>{r.finished_at === null ? 'running' : fmtSpan(r.finished_at - r.started_at)}</td>
              <td>{resultOf(r)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length === 0 && !error && <div className="runs-empty">No runs yet</div>}
      {more && oldest !== undefined && (
        <button type="button" onClick={() => void page(slug, oldest.started_at, oldest.id)}>
          Load older
        </button>
      )}
    </div>
  )
}
