import { useEffect, useMemo, useState } from 'react'
import { api, deployOpsApi } from '../../api/client'
import type { DeployAgentsChoice, DeployPreview, PackageBuild, ServerService } from '../../types'
import { AgentsPicker, KeyFields, allFilled, pick, problemsOf, serviceAddresses, usePruneKeys } from './DeployKeys'
import { message } from './WebhooksTab'

export { KEY_HINT } from './DeployKeys'

/** Deploy a package to a server, or update one deployed there to a fixed version. The owner's click is the
 * approval: one call, after which the operation runs on its own and the row shows its steps. The pasted keys
 * go in that call's body and are dropped from the page as it is sent. */
export function DeployDialog({
  server,
  services,
  mode = 'deploy',
  slug: fixedSlug,
  version: fixedVersion,
  onDone,
  onClose,
}: {
  server: string
  /** The services the server lists: each service key field shows its address there. */
  services?: ServerService[]
  mode?: 'deploy' | 'update'
  slug?: string
  version?: number
  onDone: () => void
  onClose: () => void
}) {
  const updating = mode === 'update'
  const [builds, setBuilds] = useState<PackageBuild[] | null>(null)
  const [slug, setSlug] = useState(fixedSlug ?? '')
  const [version, setVersion] = useState<number | null>(fixedVersion ?? null)
  const [tailnet, setTailnet] = useState(false)
  const [agents, setAgents] = useState<DeployAgentsChoice | null>(null)
  const [providers, setProviders] = useState<string[]>([])
  const [models, setModels] = useState<Record<string, string[]>>({})
  const [preview, setPreview] = useState<DeployPreview | null>(null)
  const [keys, setKeys] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const [errors, setErrors] = useState<string[]>([])

  useEffect(() => {
    if (updating) return
    let live = true
    api
      .packages()
      .then((all) => {
        if (!live) return
        setBuilds(all)
        const first = [...new Set(all.map((b) => b.slug))].sort()[0]
        if (first && !fixedSlug) {
          setSlug(first)
          setVersion(Math.max(...all.filter((b) => b.slug === first).map((b) => b.version)))
        }
      })
      .catch((e) => live && setErrors([message(e)]))
    return () => {
      live = false
    }
  }, [updating, fixedSlug])

  const slugs = useMemo(() => [...new Set((builds ?? []).map((b) => b.slug))].sort(), [builds])
  const versions = useMemo(
    () => (builds ?? []).filter((b) => b.slug === slug).map((b) => b.version).sort((a, b) => b - a),
    [builds, slug],
  )

  const provider = agents?.provider ?? null
  useEffect(() => {
    if (!slug || version == null) return
    let live = true
    setPreview(null)
    deployOpsApi
      .preview(server, slug, version, updating ? null : provider)
      .then((p) => {
        if (!live) return
        setPreview(p)
        if (p.agent_providers.length) {
          setProviders(p.agent_providers)
          setModels(p.agent_models ?? {})
        } else if (!p.problems.length) setProviders([])
      })
      .catch((e) => live && setPreview({ summary: '', keys_needed: [], agent_providers: [], problems: problemsOf(e) }))
    return () => {
      live = false
    }
  }, [server, slug, version, provider, updating])

  const chooseSlug = (s: string) => {
    setSlug(s)
    setAgents(null)
    setProviders([])
    const vs = (builds ?? []).filter((b) => b.slug === s).map((b) => b.version)
    setVersion(vs.length ? Math.max(...vs) : null)
  }

  const needed = useMemo(() => preview?.keys_needed ?? [], [preview])
  usePruneKeys(needed, setKeys)
  const needsAgents = !updating && providers.length > 0
  const ready =
    !!preview && !preview.problems.length && allFilled(needed, keys) && (!needsAgents || !!agents) && version != null && !busy

  const go = async () => {
    if (!ready || version == null) return
    const sent = pick(needed, keys)
    setKeys({}) // the keys leave the page with this request
    setBusy(true)
    setErrors([])
    try {
      if (updating) await deployOpsApi.update({ server, slug, version, keys: sent })
      else
        await deployOpsApi.deploy({
          server,
          slug,
          version,
          listen_tailnet: tailnet,
          agents: needsAgents ? agents : null,
          keys: sent,
        })
      onDone()
    } catch (e) {
      setErrors(problemsOf(e))
    } finally {
      setBusy(false)
    }
  }

  const title = updating ? `Update ${slug} on ${server}` : `Deploy to ${server}`
  const shownProblems = [...(preview?.problems ?? []), ...errors]
  return (
    <div className="hid-overlay">
      <div className="hid-dialog modal-wide deployed-dialog" role="dialog" aria-modal="true" aria-label={title}>
        <div className="hid-head">{title}</div>
        <div className="modal-split">
          <div className="settings-edit deployed-form">
            {!updating && (
              <>
                <label htmlFor="deploy-package">Package</label>
                <select id="deploy-package" aria-label="Package" value={slug} onChange={(e) => chooseSlug(e.target.value)}>
                  {!slugs.length && <option value="">{builds ? 'no packages built yet' : '…'}</option>}
                  {slugs.map((s) => (
                    <option key={s} value={s}>
                      {s}
                    </option>
                  ))}
                </select>
                <label htmlFor="deploy-version">Version</label>
                <select
                  id="deploy-version"
                  aria-label="Version"
                  value={version ?? ''}
                  onChange={(e) => setVersion(Number(e.target.value))}
                >
                  {versions.map((v) => (
                    <option key={v} value={v}>
                      {v}
                    </option>
                  ))}
                </select>
                <label className="settings-switch deployed-check">
                  <input type="checkbox" checked={tailnet} onChange={(e) => setTailnet(e.target.checked)} />
                  Also listen on the server's tailnet address
                </label>
                {needsAgents && <AgentsPicker idPrefix="deploy" providers={providers} models={models} value={agents} onChange={setAgents} />}
              </>
            )}
            <KeyFields idPrefix="deploy" names={needed} keys={keys} onChange={setKeys} server={server} addresses={serviceAddresses(services)} />
          </div>
          <div className="modal-col">
            {preview === null && slug ? (
              <div className="settings-hint">Checking…</div>
            ) : (
              preview?.summary && <pre className="deployed-summary">{preview.summary}</pre>
            )}
            {shownProblems.length > 0 && (
              <div className="settings-err deployed-alert" role="alert">
                <ul className="deployed-problems">
                  {shownProblems.map((p, i) => (
                    <li key={i}>{p}</li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </div>
        <div className="hid-actions">
          <button type="button" className="pp-quiet" disabled={busy} onClick={onClose}>
            Cancel
          </button>
          <button type="button" disabled={!ready} onClick={() => void go()}>
            {busy ? (updating ? 'Updating…' : 'Deploying…') : updating ? `Update to v${version}` : 'Deploy'}
          </button>
        </div>
      </div>
    </div>
  )
}
