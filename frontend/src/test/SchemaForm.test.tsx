import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

vi.mock('@monaco-editor/react', () => ({
  default: ({ defaultValue, onChange }: { defaultValue?: string; onChange?: (v: string | undefined) => void }) => (
    <textarea data-testid="code-editor" defaultValue={defaultValue ?? ''} onChange={(e) => onChange?.(e.target.value)} />
  ),
}))

vi.mock('../components/monacoSetup', () => ({})) // keep real Monaco out of jsdom

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  const model = (id: string, provider: string, media = false) => ({
    id, provider, input_per_m: 0, output_per_m: 0, cache_write_per_m: null, cache_read_per_m: null, context: null, media,
  })
  return {
    ...actual,
    api: {
      models: vi.fn(async () => ({
        providers: [
          { name: 'anthropic', kind: 'anthropic', base_url: null, api_key_env: null },
          { name: 'fake', kind: 'fake', base_url: null, api_key_env: null },
          { name: 'together', kind: 'openai_compat', base_url: null, api_key_env: null },
          { name: 'deepinfra', kind: 'openai_compat', base_url: null, api_key_env: null },
        ],
        models: [
          model('claude-opus-5-5', 'anthropic'), model('claude-haiku-4-5', 'anthropic'), model('fake-echo', 'fake'),
          model('black-forest-labs/FLUX.1-kontext-pro', 'together', true), model('meta-llama/Llama-4', 'together'),
          model('google/nano-banana-2', 'deepinfra', true),
        ],
      })),
    },
  }
})

import SchemaForm from '../components/SchemaForm'
import { useModels } from '../store/models'

const schema = {
  type: 'object',
  properties: {
    output_format: { title: 'Output Format', type: 'string', enum: ['text', 'json'], default: 'text' },
    inputs: { title: 'Inputs', type: 'array', items: { type: 'string' }, default: ['input'] },
    include_goal: { title: 'Include Goal', type: 'boolean', default: true },
    prompt: { title: 'Prompt', type: 'string', default: '{{input}}' },
  },
}

const value = { output_format: 'text', inputs: ['input'], include_goal: true, prompt: '{{input}}' }

function renderForm(onChange = vi.fn(), widgets: Record<string, string> = {}, variables: string[] = []) {
  render(<SchemaForm schema={schema} value={value} widgets={widgets} onChange={onChange} variables={variables} />)
  return onChange
}

describe('SchemaForm', () => {
  it('renders enum as select and emits change', async () => {
    const onChange = renderForm()
    const select = screen.getByLabelText('Output Format')
    expect(select.tagName).toBe('SELECT')
    await userEvent.selectOptions(select, 'json')
    expect(onChange).toHaveBeenCalledWith({ output_format: 'json' })
  })

  it('renders array-of-string tag editor and adds a tag', async () => {
    const onChange = renderForm()
    expect(screen.getByText('input')).toBeInTheDocument()
    await userEvent.type(screen.getByLabelText('Inputs'), 'documents{Enter}')
    expect(onChange).toHaveBeenCalledWith({ inputs: ['input', 'documents'] })
  })

  it('boolean checkbox toggles', async () => {
    const onChange = renderForm()
    const box = screen.getByLabelText('Include Goal')
    expect(box).toBeChecked()
    await userEvent.click(box)
    expect(onChange).toHaveBeenCalledWith({ include_goal: false })
  })

  it('prompt widget shows variable chips', async () => {
    renderForm(vi.fn(), { prompt: 'prompt' }, ['input', 'goal'])
    expect(screen.getByTestId('code-editor')).toHaveValue('{{input}}')
    expect(screen.getByRole('button', { name: '{{input}}' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '{{goal}}' })).toBeInTheDocument()
  })

  it('model widget lists only the selected provider models', async () => {
    const llm = {
      properties: {
        provider: { title: 'Provider', type: 'string', default: 'anthropic' },
        model: { title: 'Model', type: 'string', default: 'claude-opus-5-5' },
      },
    }
    const options = (label: string) =>
      Array.from((screen.getByLabelText(label) as HTMLSelectElement).options).map((o) => o.value)
    const onChange = vi.fn()
    const { rerender } = render(
      <SchemaForm schema={llm} value={{ provider: 'anthropic', model: 'claude-opus-5-5' }} widgets={{ model: 'model' }} onChange={onChange} />,
    )
    await screen.findByRole('option', { name: 'fake' })
    expect(options('Model')).toEqual(['claude-opus-5-5', 'claude-haiku-4-5'])
    await userEvent.selectOptions(screen.getByLabelText('Provider'), 'fake')
    expect(onChange).toHaveBeenLastCalledWith({ provider: 'fake', model: 'fake-echo' })
    rerender(
      <SchemaForm schema={llm} value={{ provider: 'fake', model: 'fake-echo' }} widgets={{ model: 'model' }} onChange={onChange} />,
    )
    expect(options('Model')).toEqual(['fake-echo'])
    await userEvent.selectOptions(screen.getByLabelText('Provider'), 'anthropic')
    expect(onChange).toHaveBeenLastCalledWith({ provider: 'anthropic', model: 'claude-opus-5-5' })
  })
  const llm = {
    properties: {
      provider: { title: 'Provider', type: 'string', default: 'anthropic' },
      model: { title: 'Model', type: 'string', default: 'claude-opus-5-5' },
    },
  }

  it('provider switch never auto-selects a media model', async () => {
    const onChange = vi.fn()
    render(<SchemaForm schema={llm} value={{ provider: 'anthropic', model: 'claude-opus-5-5' }} widgets={{ model: 'model' }} onChange={onChange} />)
    await screen.findByRole('option', { name: 'together' })
    await userEvent.selectOptions(screen.getByLabelText('Provider'), 'together')
    expect(onChange).toHaveBeenLastCalledWith({ provider: 'together', model: 'meta-llama/Llama-4' })
    await userEvent.selectOptions(screen.getByLabelText('Provider'), 'deepinfra')
    expect(onChange).toHaveBeenLastCalledWith({ provider: 'deepinfra', model: '' })
  })

  it('model field hides media models', async () => {
    render(<SchemaForm schema={llm} value={{ provider: 'together', model: 'meta-llama/Llama-4' }} widgets={{ model: 'model' }} onChange={vi.fn()} />)
    await screen.findByRole('option', { name: 'together' })
    const options = Array.from((screen.getByLabelText('Model') as HTMLSelectElement).options).map((o) => o.value)
    expect(options).toEqual(['meta-llama/Llama-4'])
  })

  it('LLM model field shows the model details', async () => {
    useModels.setState({
      data: {
        providers: [{ name: 'anthropic', kind: 'anthropic', base_url: null, api_key_env: null, source: 'shared', local: false, key: 'env' }],
        models: [
          { provider: 'anthropic', id: 'claude-opus-5-5', input_per_m: 5, output_per_m: 25, cache_write_per_m: null, cache_read_per_m: null, per_image: null, per_input_image: null, per_second: null, source: 'shared', shadows_shared: false, priced: true, free: false },
        ],
        errors: { shared: null, local: null },
      },
    })
    const llm = {
      properties: {
        provider: { title: 'Provider', type: 'string', default: 'anthropic' },
        model: { title: 'Model', type: 'string', default: 'claude-opus-5-5' },
      },
    }
    render(<SchemaForm schema={llm} value={{ provider: 'anthropic', model: 'claude-opus-5-5' }} widgets={{ model: 'model' }} onChange={vi.fn()} />)
    expect(await screen.findByText(/key from \.env/)).toBeInTheDocument()
    expect(screen.getByText('25.00')).toBeInTheDocument()
  })
})
