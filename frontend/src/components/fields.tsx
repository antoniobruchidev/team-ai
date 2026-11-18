import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { useModels } from '../store/models'
import { isLive, useRun } from '../store/run'
import type { ModelsResponse } from '../types'
import { ModelDetails } from './ModelDetails'
import CodeEditor, { type CodeEditorHandle } from './CodeEditor'

export interface FieldProps<T> {
  id: string
  value: T
  nullable: boolean
  onChange: (value: T) => void
}

export function TextField({ id, value, onChange }: FieldProps<unknown>) {
  return (
    <input id={id} className="sf-input" value={typeof value === 'string' ? value : ''} onChange={(e) => onChange(e.target.value)} />
  )
}

export function EnumField({ id, value, options, nullable, onChange }: FieldProps<unknown> & { options: unknown[] }) {
  const current = value === null || value === undefined ? '' : String(value)
  return (
    <select
      id={id}
      className="sf-input"
      value={current}
      onChange={(e) => {
        const picked = options.find((o) => String(o) === e.target.value)
        onChange(picked === undefined ? null : picked)
      }}
    >
      {(nullable || current === '') && <option value="">—</option>}
      {options.map((o) => (
        <option key={String(o)} value={String(o)}>
          {String(o)}
        </option>
      ))}
    </select>
  )
}

export function NumberField({ id, value, nullable, integer, onChange }: FieldProps<unknown> & { integer: boolean }) {
  const shown = typeof value === 'number' ? String(value) : ''
  const [draft, setDraft] = useState(shown)
  const [synced, setSynced] = useState(value)
  if (synced !== value) {
    // value changed from outside: resync, but keep e.g. "1." while typing 1.5
    setSynced(value)
    if (!(draft !== '' && Number(draft) === value)) setDraft(shown)
  }
  return (
    <input
      id={id}
      className="sf-input"
      type="number"
      step={integer ? 1 : 'any'}
      value={draft}
      onChange={(e) => {
        const text = e.target.value
        setDraft(text)
        if (text === '') {
          if (nullable) onChange(null)
          return
        }
        const n = Number(text)
        if (Number.isFinite(n)) onChange(integer ? Math.trunc(n) : n)
      }}
    />
  )
}

export function BoolField({ id, value, onChange }: FieldProps<unknown>) {
  return <input id={id} type="checkbox" checked={value === true} onChange={(e) => onChange(e.target.checked)} />
}

export function TagsField({ id, value, onChange }: FieldProps<unknown>) {
  const tags = Array.isArray(value) ? value.map(String) : []
  const [draft, setDraft] = useState('')
  const commit = () => {
    const tag = draft.trim()
    setDraft('')
    if (tag && !tags.includes(tag)) onChange([...tags, tag])
  }
  const onKey = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter' || e.key === ',') {
      e.preventDefault()
      commit()
    } else if (e.key === 'Backspace' && draft === '' && tags.length) {
      onChange(tags.slice(0, -1))
    }
  }
  return (
    <div className="sf-tags">
      {tags.map((t) => (
        <span key={t} className="sf-tag">
          {t}
          <button type="button" aria-label={`remove ${t}`} onClick={() => onChange(tags.filter((x) => x !== t))}>
            ×
          </button>
        </span>
      ))}
      <input
        id={id}
        className="sf-tag-input"
        value={draft}
        placeholder="add…"
        onChange={(e) => setDraft(e.target.value.replace(',', ''))}
        onKeyDown={onKey}
        onBlur={commit}
      />
    </div>
  )
}

/** JSON value edited as text: emits parsed JSON only while the text is valid. */
export function JsonField({ id, value, nullable, onChange, editor }: FieldProps<unknown> & { editor: boolean }) {
  const serialize = (v: unknown) => (v === null || v === undefined ? '' : JSON.stringify(v, null, 2))
  const [text, setText] = useState(() => serialize(value))
  const [invalid, setInvalid] = useState(false)
  const update = (next: string) => {
    setText(next)
    if (next.trim() === '' && nullable) {
      setInvalid(false)
      onChange(null)
      return
    }
    try {
      const parsed: unknown = JSON.parse(next)
      setInvalid(false)
      onChange(parsed)
    } catch {
      setInvalid(true)
    }
  }
  return (
    <>
      {editor ? (
        <CodeEditor value={text} language="json" onChange={update} />
      ) : (
        <textarea id={id} className="sf-input sf-json" rows={4} value={text} onChange={(e) => update(e.target.value)} />
      )}
      {invalid && <div className="sf-error">invalid JSON</div>}
    </>
  )
}

export function CodeField({ value, language, onChange }: FieldProps<unknown> & { language: string }) {
  return <CodeEditor value={typeof value === 'string' ? value : ''} language={language} onChange={onChange} />
}

export function PromptField({ value, variables, onChange }: FieldProps<unknown> & { variables: string[] }) {
  const editor = useRef<CodeEditorHandle>(null)
  return (
    <>
      {variables.length > 0 && (
        <div className="sf-chips">
          {variables.map((v) => (
            <button key={v} type="button" className="sf-chip" onClick={() => editor.current?.insert(`{{${v}}}`)}>
              {`{{${v}}}`}
            </button>
          ))}
        </div>
      )}
      <CodeEditor ref={editor} value={typeof value === 'string' ? value : ''} language="jinja" onChange={onChange} />
    </>
  )
}

function useCatalog(): ModelsResponse | null {
  const catalog = useModels((s) => s.catalog)
  useEffect(() => {
    if (!useModels.getState().catalog) void useModels.getState().loadCatalog()
  }, [])
  return catalog
}

/** Select over a catalog list; free text when the catalog has nothing to offer. */
function CatalogSelect({ id, value, options, onChange }: FieldProps<unknown> & { options: string[] }) {
  const current = typeof value === 'string' ? value : ''
  if (options.length === 0) return <TextField id={id} value={value} nullable={false} onChange={onChange} />
  return (
    <select id={id} className="sf-input" value={current} onChange={(e) => onChange(e.target.value)}>
      {!options.includes(current) && (
        <option value={current} disabled>
          {current ? `${current} (not in catalog)` : '—'}
        </option>
      )}
      {options.map((o) => (
        <option key={o} value={o}>
          {o}
        </option>
      ))}
    </select>
  )
}

/** The chat models of one provider: image and video models (`media`) are not offered to an LLM node. */
function chatModels(data: ModelsResponse | null, provider: unknown): string[] {
  return data?.models.filter((m) => m.provider === provider && !m.media).map((m) => m.id) ?? []
}

/** Changing provider also resets a model that the new provider's catalog lacks. */
export function ProviderField(
  props: FieldProps<unknown> & { model: unknown; onPatch: (patch: Record<string, unknown>) => void },
) {
  const { model, onPatch, ...rest } = props
  const data = useCatalog()
  const onChange = (provider: unknown) => {
    const ids = chatModels(data, provider)
    if (typeof model === 'string' && ids.includes(model)) onPatch({ provider })
    else onPatch({ provider, model: ids[0] ?? '' })
  }
  return <CatalogSelect {...rest} onChange={onChange} options={data?.providers.map((p) => p.name) ?? []} />
}

export function ModelField(props: FieldProps<unknown> & { provider: unknown }) {
  const data = useCatalog()
  const options = chatModels(data, props.provider)
  const locked = isLive(useRun((s) => s.status))
  return (
    <>
      <CatalogSelect {...props} options={options} />
      {typeof props.provider === 'string' && typeof props.value === 'string' && (
        <ModelDetails provider={props.provider} model={props.value} locked={locked} />
      )}
    </>
  )
}
