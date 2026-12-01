import { useEffect, useId, useState } from 'react'
import { deployerApi } from '../api/client'
import type { DeployServer, NodeTypeInfo, WfNode } from '../types'
import SchemaForm from './SchemaForm'

const KINDS: [string, string][] = [
  ['managed', 'Managed'],
  ['folder', 'A folder on this machine'],
  ['server', 'On a server'],
]
const OWN = ['kind', 'server', 'folder', 'access', 'path']

/** A Storage node's settings: where its files live, then the fields that kind needs. */
export default function StorageSettings({
  node,
  info,
  onChange,
}: {
  node: WfNode
  info: NodeTypeInfo
  onChange: (patch: Record<string, unknown>) => void
}) {
  const id = useId()
  const kind = String(node.config.kind ?? 'managed')
  const server = String(node.config.server ?? '')
  const folder = String(node.config.folder ?? '')
  const [servers, setServers] = useState<DeployServer[] | null>(null)

  useEffect(() => {
    if (kind !== 'server') return
    let live = true
    deployerApi
      .servers()
      .then((r) => live && setServers(r))
      .catch(() => live && setServers([]))
    return () => {
      live = false
    }
  }, [kind])

  const props = (info.config_schema.properties ?? {}) as Record<string, unknown>
  const keep = (names: string[]) => ({
    ...info.config_schema,
    properties: Object.fromEntries(Object.entries(props).filter(([k]) => names.includes(k))),
  })
  const rest = kind === 'folder' ? ['path', 'access', 'cap_gb'] : ['cap_gb']
  const others = Object.keys(props).filter((k) => !OWN.includes(k) && k !== 'cap_gb')

  const setKind = (next: string) => {
    if (next === 'server') onChange({ kind: next, access: 'read' })
    else if (kind === 'server') onChange({ kind: next, server: '', folder: '' })
    else onChange({ kind: next })
  }

  const usable = (servers ?? []).filter((s) => s.folders !== undefined || s.state === 'setup_old')
  const picked = usable.find((s) => s.name === server)
  const folders = picked?.folders ?? []

  return (
    <>
      <div className="sf">
        <div className="sf-field">
          <label htmlFor={`${id}-kind`} className="sf-label">
            kind
          </label>
          <select id={`${id}-kind`} className="sf-input" value={kind} onChange={(e) => setKind(e.target.value)}>
            {KINDS.map(([v, label]) => (
              <option key={v} value={v}>
                {label}
              </option>
            ))}
          </select>
        </div>
        {kind === 'server' && (
          <>
            {servers && usable.length === 0 && (
              <div className="sf-hint">No server lists a folder yet: add one in Settings → Deployed.</div>
            )}
            {usable.length > 0 && (
              <div className="sf-field">
                <label htmlFor={`${id}-server`} className="sf-label">
                  server
                </label>
                <select
                  id={`${id}-server`}
                  className="sf-input"
                  value={server}
                  onChange={(e) => onChange({ server: e.target.value, folder: '' })}
                >
                  <option value="">—</option>
                  {usable.map((s) => (
                    <option key={s.name} value={s.name}>
                      {s.name}
                    </option>
                  ))}
                </select>
              </div>
            )}
            {picked?.state === 'setup_old' && (
              <div className="sf-hint">Run this server&apos;s setup step again to read its folders.</div>
            )}
            {picked && picked.state !== 'setup_old' && folders.length === 0 && (
              <div className="sf-hint">This server lists no folders yet: add one in Settings → Deployed.</div>
            )}
            {picked && folders.length > 0 && (
              <div className="sf-field">
                <label htmlFor={`${id}-folder`} className="sf-label">
                  folder
                </label>
                <select id={`${id}-folder`} className="sf-input" value={folder} onChange={(e) => onChange({ folder: e.target.value })}>
                  <option value="">—</option>
                  {folders.map((f) => (
                    <option key={f.name} value={f.name}>
                      {f.name}
                    </option>
                  ))}
                </select>
              </div>
            )}
            <div className="sf-field">
              <span className="sf-label">access</span>
              <span>Read-only</span>
            </div>
          </>
        )}
      </div>
      <SchemaForm schema={keep([...others, ...rest])} value={node.config} onChange={onChange} />
    </>
  )
}
