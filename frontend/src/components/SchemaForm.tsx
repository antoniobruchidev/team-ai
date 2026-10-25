import { useId, type ReactNode } from 'react'
import {
  BoolField, CodeField, EnumField, JsonField, ModelField, NumberField, PromptField, ProviderField,
  TagsField, TextField,
} from './fields'

type Schema = Record<string, unknown>

interface Props {
  schema: Schema
  value: Record<string, unknown>
  widgets?: Record<string, string>
  onChange: (patch: Record<string, unknown>) => void
  variables?: string[]
}

interface Resolved {
  schema: Schema
  nullable: boolean
}

function deref(s: Schema, defs: Record<string, Schema>): Schema {
  const ref = s.$ref
  if (typeof ref === 'string' && ref.startsWith('#/$defs/')) {
    const target = defs[ref.slice('#/$defs/'.length)]
    if (target) return { ...target, ...s, $ref: undefined }
  }
  return s
}

/** Unwraps pydantic's `anyOf: [X, {type: null}]` and `$ref`s into a single schema. */
function resolveField(raw: Schema, defs: Record<string, Schema>): Resolved {
  let s = deref(raw, defs)
  let nullable = false
  const anyOf = s.anyOf
  if (Array.isArray(anyOf)) {
    const branches = (anyOf as Schema[]).map((b) => deref(b, defs))
    const rest = branches.filter((b) => b.type !== 'null')
    nullable = rest.length < branches.length
    if (rest.length === 1) s = { ...rest[0], ...s, anyOf: undefined, type: rest[0].type }
  }
  if (Array.isArray(s.type)) {
    const types = (s.type as string[]).filter((t) => t !== 'null')
    nullable ||= types.length < s.type.length
    if (types.length === 1) s = { ...s, type: types[0] }
  }
  return { schema: s, nullable }
}

function isStringArray(s: Schema, defs: Record<string, Schema>): boolean {
  if (s.type !== 'array' || !s.items || typeof s.items !== 'object') return false
  return resolveField(s.items as Schema, defs).schema.type === 'string'
}

interface FieldContext {
  id: string
  name: string
  field: Resolved
  widget: string | undefined
  value: unknown
  siblings: Record<string, unknown>
  variables: string[]
  defs: Record<string, Schema>
  emit: (v: unknown) => void
  patch: (patch: Record<string, unknown>) => void
}

function renderField(ctx: FieldContext): ReactNode {
  const { id, field, widget, value, emit, defs } = ctx
  const { schema: s, nullable } = field
  const base = { id, value, nullable, onChange: emit }
  if (widget === 'prompt') return <PromptField {...base} variables={ctx.variables} />
  if (widget === 'model') return <ModelField {...base} provider={ctx.siblings.provider} />
  if (widget === 'provider') return <ProviderField {...base} model={ctx.siblings.model} onPatch={ctx.patch} />
  if (widget?.startsWith('code:')) {
    const language = widget.slice('code:'.length)
    if (language === 'json' && s.type !== 'string') return <JsonField {...base} editor />
    return <CodeField {...base} language={language} />
  }
  if (Array.isArray(s.enum)) return <EnumField {...base} options={s.enum} />
  switch (s.type) {
    case 'string':
      return <TextField {...base} />
    case 'integer':
    case 'number':
      return <NumberField {...base} integer={s.type === 'integer'} />
    case 'boolean':
      return <BoolField {...base} />
    case 'array':
      if (isStringArray(s, defs)) return <TagsField {...base} />
  }
  return <JsonField {...base} editor={false} />
}

export default function SchemaForm({ schema, value, widgets = {}, onChange, variables = [] }: Props) {
  const formId = useId()
  const defs = (schema.$defs ?? {}) as Record<string, Schema>
  const properties = (schema.properties ?? {}) as Record<string, Schema>
  // A `provider` sibling of a model widget gets the provider catalog select.
  const hasModel = Object.values(widgets).includes('model')
  return (
    <div className="sf">
      {Object.entries(properties).map(([name, raw]) => {
        const field = resolveField(raw, defs)
        const id = `${formId}-${name}`
        const title = typeof field.schema.title === 'string' ? field.schema.title : name
        const description = typeof field.schema.description === 'string' ? field.schema.description : null
        const widget = widgets[name] ?? (hasModel && name === 'provider' ? 'provider' : undefined)
        const inline = field.schema.type === 'boolean' && !widget
        const control = renderField({
          id, name, field, widget, value: value[name], siblings: value, variables, defs,
          emit: (v) => onChange({ [name]: v }),
          patch: onChange,
        })
        return (
          <div key={name} className={inline ? 'sf-field sf-inline' : 'sf-field'}>
            {inline && control}
            <label htmlFor={id} className="sf-label">
              {title}
            </label>
            {!inline && control}
            {description && <div className="sf-hint">{description}</div>}
          </div>
        )
      })}
    </div>
  )
}
