import { useEffect } from 'react'
import { ApiError } from '../../api/client'
import type { DeployAgentsChoice } from '../../types'
import { SecretInput, message } from './WebhooksTab'

/** Under every pasted key: the owner makes one key per server, with its own limit. */
export const KEY_HINT = 'a separate key made for this server; set a spending limit at the provider'

/** A refusal's lines: the Deployer's `problems` one by one, else the server's text verbatim. */
export function problemsOf(e: unknown): string[] {
  if (e instanceof ApiError && e.detail && typeof e.detail === 'object' && !Array.isArray(e.detail)) {
    const problems = (e.detail as { problems?: unknown }).problems
    if (Array.isArray(problems) && problems.length) return problems.map(String)
  }
  return [message(e)]
}

/** `5.0 MB`. */
export function formatBytes(n: number): string {
  const units = ['bytes', 'KB', 'MB', 'GB', 'TB']
  let i = 0
  let v = n
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024
    i += 1
  }
  return i === 0 ? `${n} bytes` : `${v.toFixed(1)} ${units[i]}`
}

/** True when every needed key has a value. */
export const allFilled = (needed: string[], keys: Record<string, string>) => needed.every((k) => (keys[k] ?? '') !== '')

/** Just the needed keys, for the request body. */
export const pick = (needed: string[], keys: Record<string, string>) => Object.fromEntries(needed.map((k) => [k, keys[k] ?? '']))

/** Keeps only the keys still `needed` (a provider change drops the old provider's key). */
export function usePruneKeys(needed: string[], setKeys: (f: (k: Record<string, string>) => Record<string, string>) => void) {
  const names = needed.join('\n')
  useEffect(() => {
    const keep = new Set(names ? names.split('\n') : [])
    setKeys((k) => {
      const kept = Object.fromEntries(Object.entries(k).filter(([n]) => keep.has(n)))
      return Object.keys(kept).length === Object.keys(k).length ? k : kept
    })
  }, [names, setKeys])
}

/** One password field (with Show) per key name, each with the hint. The values live only until the request is sent. */
export function KeyFields({
  idPrefix,
  names,
  keys,
  onChange,
}: {
  idPrefix: string
  names: string[]
  keys: Record<string, string>
  onChange: (keys: Record<string, string>) => void
}) {
  return (
    <>
      {names.map((name) => {
        const id = `${idPrefix}-key-${name.replace(/[^A-Za-z0-9_-]/g, '_')}`
        return (
          <div key={name} className="deployed-key">
            <label htmlFor={id}>{name}</label>
            <SecretInput id={id} label={name} value={keys[name] ?? ''} onChange={(v) => onChange({ ...keys, [name]: v })} />
            <div className="settings-hint">{KEY_HINT}</div>
          </div>
        )
      })}
    </>
  )
}

/** The agents' provider and model, both from the package's own config/models.yaml (blank model: the
 * provider's default there). */
export function AgentsPicker({
  idPrefix,
  providers,
  models,
  value,
  onChange,
}: {
  idPrefix: string
  providers: string[]
  models: Record<string, string[]>
  value: DeployAgentsChoice | null
  onChange: (v: DeployAgentsChoice | null) => void
}) {
  const provider = value?.provider ?? ''
  const offered = models[provider] ?? []
  return (
    <>
      <label htmlFor={`${idPrefix}-agents-provider`}>Agents provider</label>
      <select
        id={`${idPrefix}-agents-provider`}
        aria-label="Agents provider"
        value={provider}
        onChange={(e) => onChange(e.target.value ? { provider: e.target.value, model: null } : null)}
      >
        <option value="">choose…</option>
        {providers.map((p) => (
          <option key={p} value={p}>
            {p}
          </option>
        ))}
      </select>
      <label htmlFor={`${idPrefix}-agents-model`}>Agents model</label>
      <select
        id={`${idPrefix}-agents-model`}
        aria-label="Agents model"
        value={value?.model ?? ''}
        disabled={!provider}
        onChange={(e) => provider && onChange({ provider, model: e.target.value || null })}
      >
        <option value="">the provider's default</option>
        {offered.map((m) => (
          <option key={m} value={m}>
            {m}
          </option>
        ))}
      </select>
      <div className="settings-hint">For the package's agent steps and box agents: one of the providers it ships.</div>
    </>
  )
}
