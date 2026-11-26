import { useEffect, useRef, useState } from 'react'
import { CodespacesPanel } from '../CodespacesDialog'
import { GitHubPanel } from '../GitHubDialog'
import { RoutinePanel } from '../RoutineDialog'
import { TelegramPanel } from '../TelegramDialog'
import { AgentsTab } from './AgentsTab'
import { ModelsTab } from './ModelsTab'
import { ServicesTab } from './ServicesTab'
import { PackagesTab } from './PackagesTab'
import { DeployedTab } from './DeployedTab'
import { DevicesTab } from './DevicesTab'
import { MovesTab } from './MovesTab'
import { WebhooksTab } from './WebhooksTab'

export type SettingsTab = 'models' | 'services' | 'agents' | 'webhooks' | 'packages' | 'deployed' | 'devices' | 'moves' | 'telegram' | 'github' | 'routine' | 'codespaces'

const TABS: { id: SettingsTab; label: string }[] = [
  { id: 'models', label: 'Models' },
  { id: 'services', label: 'Services' },
  { id: 'agents', label: 'Agents' },
  { id: 'webhooks', label: 'Webhooks' },
  { id: 'packages', label: 'Packages' },
  { id: 'deployed', label: 'Deployed' },
  { id: 'devices', label: 'Devices' },
  { id: 'moves', label: 'Moves' },
  { id: 'telegram', label: 'Telegram' },
  { id: 'github', label: 'GitHub' },
  { id: 'routine', label: 'Routine' },
  { id: 'codespaces', label: 'Codespaces' },
]
const KEY = 'teamai.settings.tab'
const isTab = (v: unknown): v is SettingsTab => TABS.some((t) => t.id === v)

function remembered(): SettingsTab {
  try {
    const v = localStorage.getItem(KEY)
    if (isTab(v)) return v
  } catch {
    // storage blocked: start on Models
  }
  return 'models'
}

export function SettingsWindow({ onClose, initialTab }: { onClose: () => void; initialTab?: SettingsTab }) {
  const [tab, setTab] = useState<SettingsTab>(() => initialTab ?? remembered())
  const ref = useRef<HTMLDivElement>(null)

  useEffect(() => {
    ref.current?.focus()
  }, [])

  const pick = (t: SettingsTab) => {
    setTab(t)
    try {
      localStorage.setItem(KEY, t)
    } catch {
      // storage blocked: the tab still switches
    }
  }

  return (
    <div className="hid-overlay">
      <div
        ref={ref}
        tabIndex={-1}
        className="settings-window"
        role="dialog"
        aria-modal="true"
        aria-label="Settings"
        onKeyDown={(e) => {
          if (e.key === 'Escape') onClose()
        }}
      >
        <div className="hid-head settings-head">
          Settings
          <button type="button" className="settings-close" aria-label="Close Settings" title="Close" onClick={onClose}>
            ×
          </button>
        </div>
        <div className="settings-tabs" role="tablist">
          {TABS.map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={tab === t.id}
              className={tab === t.id ? 'settings-tab settings-tab-on' : 'settings-tab'}
              onClick={() => pick(t.id)}
            >
              {t.label}
            </button>
          ))}
        </div>
        <div className="settings-body" role="tabpanel">
          {tab === 'models' && <ModelsTab />}
          {tab === 'services' && <ServicesTab />}
          {tab === 'agents' && <AgentsTab />}
          {tab === 'webhooks' && <WebhooksTab onClose={onClose} />}
          {tab === 'packages' && <PackagesTab />}
          {tab === 'deployed' && <DeployedTab />}
          {tab === 'devices' && <DevicesTab />}
          {tab === 'moves' && <MovesTab />}
          {tab === 'telegram' && <TelegramPanel onClose={onClose} />}
          {tab === 'github' && <GitHubPanel onClose={onClose} />}
          {tab === 'routine' && <RoutinePanel onClose={onClose} />}
          {tab === 'codespaces' && <CodespacesPanel onClose={onClose} />}
        </div>
      </div>
    </div>
  )
}
