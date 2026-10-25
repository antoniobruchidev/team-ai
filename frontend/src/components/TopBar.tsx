import { useWorkflow } from '../store/workflow'

export default function TopBar() {
  const name = useWorkflow((s) => s.workflow?.name ?? '')
  const saving = useWorkflow((s) => s.saving)
  const dirty = useWorkflow((s) => s.dirty)
  const invalid = useWorkflow((s) => s.issues.some((i) => i.level === 'error'))

  const status = saving ? 'saving…' : invalid ? 'invalid' : dirty ? 'unsaved' : 'saved'
  const chipClass = saving ? 'saving' : invalid ? 'invalid' : dirty ? 'unsaved' : 'saved'

  return (
    <div className="topbar">
      <span className="topbar-name">{name || 'Harness Canvas'}</span>
      {name && <span className={`chip chip-${chipClass}`}>{status}</span>}
      <div className="topbar-actions">
        <button type="button" disabled>Run</button>
        <button type="button" disabled>Step</button>
        <button type="button" disabled>Stop</button>
      </div>
    </div>
  )
}
