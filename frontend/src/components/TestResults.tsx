import { useState } from 'react'
import type { ProposalTest, TestCheck, TestReached, TestRecord, TestRule, TestWritten } from '../types'
import { dollars } from './settings/prices'

const SITES = '(sites)'
const FOLD_AT = 120

const json = (v: unknown) => JSON.stringify(v, null, 2) ?? 'undefined'
const oneLine = (v: unknown) => JSON.stringify(v) ?? 'undefined'

/** A value in one block; a long one shows its start until `Show all`. */
function Fold({ text }: { text: string }) {
  const [open, setOpen] = useState(false)
  const long = text.length > FOLD_AT || text.split('\n').length > 3
  return (
    <>
      <pre className="tr-value">{open || !long ? text : `${text.slice(0, FOLD_AT).split('\n').slice(0, 3).join('\n')}…`}</pre>
      {long && (
        <button type="button" className="tr-link" onClick={() => setOpen(!open)}>
          {open ? 'Show less' : 'Show all'}
        </button>
      )}
    </>
  )
}

function Rule({ rule }: { rule: TestRule }) {
  if ('equals' in rule) return <>{`equals ${oneLine(rule.equals)}`}</>
  if (rule.contains !== undefined) return <>{`contains ${oneLine(rule.contains)}`}</>
  if (rule.matches !== undefined) return <>{`matches ${rule.matches}`}</>
  if (rule.schema !== undefined) {
    return (
      <>
        <span>schema</span>
        <Fold text={json(rule.schema)} />
      </>
    )
  }
  return <>{rule.present === false ? 'absent' : 'present'}</>
}

/** The fields of a test row or of the test a proposal carries. */
function view(test: TestRecord | ProposalTest) {
  if ('body' in test) {
    return { ...test, inputs: test.body.inputs, expected: test.body.expected }
  }
  return test
}

const times = (n: number) => `refused ${n} ${n === 1 ? 'time' : 'times'}`

/** `2 connections, up 9 B, down 9 B (refused 1 time)`, or `refused 3 times` for a host only refused. */
function siteText(r: TestReached): string {
  const refused = r.refused ?? 0
  if (!r.connections) return refused ? times(refused) : 'no connections'
  const used = `${r.connections} connections, up ${bytes(r.bytes_up ?? 0)}, down ${bytes(r.bytes_down ?? 0)}`
  return refused ? `${used} (${times(refused)})` : used
}

const bytes = (n: number) => (n < 1024 ? `${n} B` : n < 1024 * 1024 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1024 / 1024).toFixed(1)} MB`)

function Reached({ reached, granted, unexpected }: {
  reached: TestReached[] | null | undefined
  granted: boolean
  unexpected: Set<string>
}) {
  return (
    <div className="tr-reached">
      <div className="tr-head">Reached</div>
      {reached == null ? (
        <div className="insp-muted">
          {granted ? "not recorded: home network or this machine's ports granted" : 'not recorded: approved network'}
        </div>
      ) : reached.length === 0 ? (
        <div className="insp-muted">no sites reached</div>
      ) : (
        <ul>
          {reached.map((r) => (
            <li key={r.host} data-testid={`tr-site-${r.host}`}>
              <span className="tr-host">{r.host}</span>
              {` ${siteText(r)}`}
              {unexpected.has(r.host) && (
                <span className="tr-bad" role="img" aria-label="unexpected" title="not one of the sites expected">
                  ✗
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

function Written({ written }: { written: TestWritten }) {
  const ports = Object.entries(written)
  if (ports.length === 0) return null
  return (
    <div className="tr-written" data-testid="tr-written">
      <div className="tr-head">Wrote to scratch (deleted after the test)</div>
      {ports.map(([port, files]) => (
        <div key={port} data-testid={`tr-written-${port}`}>
          <span className="tr-host">{port}</span>
          {files.length === 0 ? (
            <div className="insp-muted">nothing written</div>
          ) : (
            <ul>
              {files.map((f, i) =>
                'more' in f ? (
                  <li key={`more-${i}`} className="insp-muted">{`and ${f.more} more`}</li>
                ) : (
                  <li key={f.name}>
                    <span>{f.name}</span>
                    {` ${bytes(f.size)}`}
                  </li>
                ),
              )}
            </ul>
          )}
        </div>
      ))}
    </div>
  )
}

/** What a node test showed: per output the rule, the actual value and whether it matched, the
 * sites it reached, its log and cost. */
export default function TestResults({ test }: { test: TestRecord | ProposalTest }) {
  const t = view(test)
  const checks: TestCheck[] = t.checks ?? []
  const byOutput = new Map(checks.map((c) => [c.output, c]))
  const outputs = Object.entries(t.expected ?? {})
  const matched = outputs.filter(([name]) => byOutput.get(name)?.ok).length
  const unexpected = new Set(
    (byOutput.get(SITES)?.actual as string[] | undefined)?.filter((h) => typeof h === 'string') ?? [],
  )
  const error = 'error' in t ? t.error : null
  const line =
    t.status === 'passed'
      ? `Passed: ${matched}/${outputs.length} outputs as expected`
      : t.status === 'failed'
        ? `Failed: ${matched}/${outputs.length}`
        : t.status === 'error'
          ? `Error: ${error ?? 'the test did not finish'}`
          : `${t.status.charAt(0).toUpperCase()}${t.status.slice(1)}`
  const done = t.status === 'passed' || t.status === 'failed'
  return (
    <div className="tr">
      <details className="tr-inputs">
        <summary>Inputs</summary>
        <pre className="tr-value">{json(t.inputs ?? {})}</pre>
      </details>
      <div className={`tr-status tr-${t.status}`}>{line}</div>
      {outputs.length > 0 && (
        <table className="tr-table">
          <thead>
            <tr>
              <th>Output</th>
              <th>Expected</th>
              <th>Actual</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {outputs.map(([name, rule]) => {
              const c = byOutput.get(name)
              return (
                <tr key={name} data-testid={`tr-out-${name}`}>
                  <td>{name}</td>
                  <td>
                    <Rule rule={rule} />
                  </td>
                  <td>
                    {c ? <Fold text={json(c.actual)} /> : null}
                    {c?.note && <div className="insp-muted">{c.note}</div>}
                  </td>
                  <td>
                    {c && (
                      <span
                        className={c.ok ? 'tr-ok' : 'tr-bad'}
                        role="img"
                        aria-label={c.ok ? 'matched' : 'did not match'}
                      >
                        {c.ok ? '✓' : '✗'}
                      </span>
                    )}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      )}
      {done && <Reached reached={t.reached} granted={!!t.granted} unexpected={unexpected} />}
      {done && t.written && <Written written={t.written} />}
      {t.log && (
        <details className="tr-log">
          <summary>Log</summary>
          <pre className="tr-value">{t.log}</pre>
        </details>
      )}
      {t.cost != null && <div className="insp-muted">{`Cost: ${dollars(t.cost)}`}</div>}
    </div>
  )
}
