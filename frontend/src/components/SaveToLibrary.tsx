import { useState } from 'react'
import { ApiError, api } from '../api/client'
import { useLibrary } from '../store/library'
import { useWorkflow } from '../store/workflow'
import type { WfNode } from '../types'
import { ReadOnlyCode } from './Proposals'

const slugify = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '')
const names = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : [])
const words = (s: string, sep: RegExp) => s.split(sep).map((x) => x.trim()).filter(Boolean)

/** The installer's output (a string) or the validation messages of a 422. */
function failure(err: unknown): string {
  if (err instanceof ApiError && Array.isArray(err.detail)) {
    return err.detail.map((d) => (d && typeof d === 'object' && 'msg' in d ? String(d.msg) : String(d))).join('\n')
  }
  return err instanceof Error ? err.message : String(err)
}

/** Publishes a Python node's code as a library node, then makes the node one. */
export default function SaveToLibrary({ node, onClose }: { node: WfNode; onClose: () => void }) {
  const inputs = names(node.config.inputs)
  const outputs = names(node.config.outputs)
  const [title, setTitle] = useState(node.title)
  const [name, setName] = useState(slugify(node.title))
  const [description, setDescription] = useState('')
  const [described, setDescribed] = useState<Record<string, string>>({})
  const [effect, setEffect] = useState<'read' | 'write'>(node.config.effect === 'write' ? 'write' : 'read')
  const [secrets, setSecrets] = useState('')
  const [packages, setPackages] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const code = typeof node.config.code === 'string' ? node.config.code : ''
  const ready = !!name && !!title.trim() && !!description.trim() && inputs.every((n) => described[n]?.trim())

  const save = async () => {
    setBusy(true)
    setError(null)
    try {
      const made = await api.createLibraryVersion({
        name,
        title: title.trim(),
        description: description.trim(),
        inputs: inputs.map((n) => ({ name: n, type: 'any', description: described[n].trim() })),
        outputs: outputs.map((n) => ({ name: n, type: 'any' })),
        config_schema: { type: 'object', properties: {} },
        secrets: words(secrets, /[\s,]+/),
        packages: words(packages, /\n/),
        effect,
        code,
      })
      await useWorkflow.getState().loadRegistry()
      useWorkflow.getState().retypeNode(node.id, `lib:${name}@${made.version}`, {})
      void useLibrary.getState().refresh()
      onClose()
    } catch (err) {
      setError(failure(err))
      setBusy(false)
    }
  }

  return (
    <div className="hid-overlay">
      <div className="hid-dialog modal-wide pp-dialog stl-dialog" role="dialog" aria-modal="true" aria-label="Save to library">
        <div className="hid-head">Save to library</div>
        <div className="modal-split">
          <div className="sf-field" role="group" aria-label="Code">
            <span className="sf-label">Code</span>
            <ReadOnlyCode text={code} />
          </div>
          <div className="sf">
            <label className="sf-field">
              <span className="sf-label">Title</span>
              <input className="sf-input" aria-label="Title" value={title} onChange={(e) => setTitle(e.target.value)} />
            </label>
            <label className="sf-field">
              <span className="sf-label">Name</span>
              <input className="sf-input" aria-label="Name" value={name} onChange={(e) => setName(e.target.value)} />
              <span className="sf-hint">Lower-case letters, digits and hyphens. Saving again under this name makes a new version.</span>
            </label>
            <label className="sf-field">
              <span className="sf-label">Description</span>
              <textarea
                className="sf-input"
                aria-label="Description"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
              />
            </label>
            {inputs.map((n) => (
              <label key={n} className="sf-field">
                <span className="sf-label">{`Input ${n}`}</span>
                <input
                  className="sf-input"
                  aria-label={`Input ${n}`}
                  placeholder="What this input is"
                  value={described[n] ?? ''}
                  onChange={(e) => setDescribed({ ...described, [n]: e.target.value })}
                />
              </label>
            ))}
            <label className="sf-field">
              <span className="sf-label">Effect</span>
              <select className="sf-input" aria-label="Effect" value={effect} onChange={(e) => setEffect(e.target.value as 'read' | 'write')}>
                <option value="read">read</option>
                <option value="write">write</option>
              </select>
            </label>
            <label className="sf-field">
              <span className="sf-label">Secrets</span>
              <input
                className="sf-input"
                aria-label="Secrets"
                placeholder="TOKEN, API_KEY"
                value={secrets}
                onChange={(e) => setSecrets(e.target.value)}
              />
            </label>
            <label className="sf-field">
              <span className="sf-label">Packages</span>
              <textarea
                className="sf-input"
                aria-label="Packages"
                placeholder="requests==2.32.3 (one per line)"
                value={packages}
                onChange={(e) => setPackages(e.target.value)}
              />
            </label>
          </div>
        </div>
        {error && (
          <div className="sf-error stl-error" role="alert">
            {error}
          </div>
        )}
        <div className="hid-actions">
          <button type="button" className="pp-quiet" disabled={busy} onClick={onClose}>
            Cancel
          </button>
          <button type="button" disabled={busy || !ready} onClick={save}>
            {busy ? 'Installing…' : 'Save to library'}
          </button>
        </div>
      </div>
    </div>
  )
}
