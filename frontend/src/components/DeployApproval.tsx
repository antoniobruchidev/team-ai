import { useEffect, useState } from 'react'
import { api, deployOpsApi } from '../api/client'
import { useApprovals } from '../store/approvals'
import type { DeployAgentsChoice, DeployPreview, DeployProposalBody, DeployProposalKind, Proposal } from '../types'
import { AgentsPicker, KeyFields, allFilled, pick, problemsOf } from './settings/DeployKeys'

export const DEPLOY_KINDS: readonly string[] = ['deploy', 'update', 'settings_push', 'remove'] satisfies DeployProposalKind[]
export const isDeployKind = (kind: string) => DEPLOY_KINDS.includes(kind)

const bodyOf = (p: Proposal) => p.body as unknown as DeployProposalBody

/** The list's one-line title of a deploy, update, settings push or remove proposal. */
export function deployWhat(p: Proposal): string {
  const b = bodyOf(p)
  const slug = p.workflow_slug
  if (p.kind === 'deploy') return `deploy ${slug} v${b.version} to ${b.server}`
  if (p.kind === 'update') return `update ${slug} on ${b.server} to v${b.version}`
  if (p.kind === 'settings_push') return `push settings to ${slug} on ${b.server}`
  return `remove ${slug} from ${b.server}`
}

/** A deploy, update, settings push or remove proposal: what it does, the keys to paste (each with Show), the
 * agents' provider and model when the package has agents, and Approve once every key is filled. The keys are
 * sent with the approval and dropped from the page as it is sent. */
export function DeployApproval({ proposal, onClose }: { proposal: Proposal; onClose: () => void }) {
  const refresh = useApprovals((s) => s.refresh)
  const b = bodyOf(proposal)
  const kind = proposal.kind
  const pending = proposal.status === 'pending' || proposal.status === 'failed'
  const previewed = pending && (kind === 'deploy' || kind === 'update') && b.version != null
  const [agents, setAgents] = useState<DeployAgentsChoice | null>(
    b.agents_provider ? { provider: b.agents_provider, model: b.agents_model ?? null } : null,
  )
  const [providers, setProviders] = useState<string[]>([])
  const [preview, setPreview] = useState<DeployPreview | null>(null)
  const [keys, setKeys] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState<'approve' | 'reject' | null>(null)
  const [errors, setErrors] = useState<string[]>([])
  const [reason, setReason] = useState('')

  const provider = kind === 'deploy' ? (agents?.provider ?? null) : null
  useEffect(() => {
    if (!previewed) return
    let live = true
    deployOpsApi
      .preview(b.server, proposal.workflow_slug, b.version as number, provider)
      .then((p) => {
        if (!live) return
        setPreview(p)
        if (p.agent_providers.length) setProviders(p.agent_providers)
      })
      .catch((e) => live && setPreview({ summary: '', keys_needed: [], agent_providers: [], problems: problemsOf(e) }))
    return () => {
      live = false
    }
  }, [previewed, b.server, b.version, proposal.workflow_slug, provider])

  const needed = kind === 'settings_push' ? (b.keys ?? []) : (preview?.keys_needed ?? [])
  const choose = kind === 'deploy' && !b.agents_provider && providers.length > 0
  const ready = (!previewed || !!preview) && allFilled(needed, keys) && (!choose || !!agents) && busy === null

  const decide = async (approve: boolean) => {
    const sent = pick(needed, keys)
    setKeys({}) // the keys leave the page with this request, whatever it answers
    setBusy(approve ? 'approve' : 'reject')
    setErrors([])
    try {
      const after = approve
        ? await deployOpsApi.approve(proposal.id, sent, choose ? agents : null)
        : await api.rejectProposal(proposal.id, reason)
      await refresh()
      if (after.not_applied) setErrors([after.not_applied])
      else onClose()
    } catch (e) {
      setErrors(problemsOf(e))
      await refresh()
    } finally {
      setBusy(null)
    }
  }

  return (
    <>
      <div className="pp-title">{deployWhat(proposal)}</div>
      <dl className="pp-facts">
        <dt>Package</dt>
        <dd>{proposal.workflow_slug}</dd>
        <dt>Server</dt>
        <dd>{b.server}</dd>
        {kind === 'deploy' && (
          <>
            <dt>Tailnet address</dt>
            <dd>{b.listen_tailnet ? 'yes' : 'no'}</dd>
            <dt>Agents</dt>
            <dd>
              {b.agents_provider
                ? `${b.agents_provider}/${b.agents_model || 'default'}`
                : providers.length
                  ? `chosen here, from ${providers.join(', ')}`
                  : 'none'}
            </dd>
          </>
        )}
      </dl>
      {kind === 'settings_push' && (
        <pre className="deployed-summary">
          {[
            `keys to paste: ${(b.keys ?? []).join(', ') || 'none'}`,
            `destinations rewritten: ${b.destinations ? 'yes' : 'no'}`,
            `new webhook secret: ${b.rotate_hook ? 'yes' : 'no'}`,
          ].join('\n')}
        </pre>
      )}
      {kind === 'remove' && (
        <div className="pp-why">
          Removes the service, the package and its stored data, and its health instance, from {b.server}.
        </div>
      )}
      {previewed && !preview && <div className="insp-muted">loading…</div>}
      {preview?.summary && <pre className="deployed-summary">{preview.summary}</pre>}
      {!!preview?.problems.length && (
        <div className="sf-error" role="alert">
          <ul className="deployed-problems">
            {preview.problems.map((p, i) => (
              <li key={i}>{p}</li>
            ))}
          </ul>
        </div>
      )}
      {pending && (choose || needed.length > 0) && (
        <div className="settings-edit deployed-form">
          {choose && <AgentsPicker idPrefix={`pp-${proposal.id}`} providers={providers} value={agents} onChange={setAgents} />}
          <KeyFields idPrefix={`pp-${proposal.id}`} names={needed} keys={keys} onChange={setKeys} />
        </div>
      )}
      {errors.length > 0 && (
        <div className="sf-error" role="alert">
          {errors.length === 1 ? errors[0] : (
            <ul className="deployed-problems">
              {errors.map((p, i) => (
                <li key={i}>{p}</li>
              ))}
            </ul>
          )}
        </div>
      )}
      {!pending ? (
        <>
          <div className="insp-muted">This proposal is already {proposal.status}.</div>
          <div className="hid-actions">
            <button type="button" className="pp-quiet" onClick={onClose}>
              Back
            </button>
          </div>
        </>
      ) : (
        <>
          <input
            className="sf-input"
            aria-label="Reason"
            placeholder="Reason (for a rejection)"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
          <div className="hid-actions">
            <button type="button" className="pp-quiet" disabled={busy !== null} onClick={onClose}>
              Back
            </button>
            <button type="button" className="pp-reject" disabled={busy !== null} onClick={() => void decide(false)}>
              {busy === 'reject' ? 'Rejecting…' : 'Reject'}
            </button>
            <button type="button" disabled={!ready} onClick={() => void decide(true)}>
              {busy === 'approve' ? 'Approving…' : 'Approve'}
            </button>
          </div>
        </>
      )}
    </>
  )
}
