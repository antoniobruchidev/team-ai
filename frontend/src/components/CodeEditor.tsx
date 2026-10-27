import Editor, { type Monaco, type OnMount } from '@monaco-editor/react'
import { forwardRef, useEffect, useImperativeHandle, useRef } from 'react'
import './monacoSetup'

export interface CodeEditorHandle {
  /** Inserts text at the cursor (or appends when the editor is not mounted yet). */
  insert: (text: string) => void
}

interface Props {
  value: string
  language: string
  onChange: (value: string) => void
  height?: number | string
  readOnly?: boolean
}

const DEBOUNCE_MS = 150

const OPTIONS = {
  minimap: { enabled: false },
  fontSize: 12,
  lineNumbers: 'off' as const,
  wordWrap: 'on' as const,
  scrollBeyondLastLine: false,
}

const READ_ONLY_OPTIONS = { ...OPTIONS, readOnly: true }

let jinjaRegistered = false

// Monaco ships no jinja grammar: a minimal Monarch tokenizer for {{ }}, {% %} and {# #}.
function registerJinja(monaco: Monaco) {
  if (jinjaRegistered) return
  jinjaRegistered = true
  monaco.languages.register({ id: 'jinja' })
  monaco.languages.setMonarchTokensProvider('jinja', {
    tokenizer: {
      root: [
        [/\{#/, { token: 'comment', next: '@comment' }],
        [/\{\{-?/, { token: 'delimiter.bracket', next: '@expr' }],
        [/\{%-?/, { token: 'delimiter.bracket', next: '@stmt' }],
        [/[^{]+/, ''],
        [/\{/, ''],
      ],
      comment: [
        [/#\}/, { token: 'comment', next: '@pop' }],
        [/./, 'comment'],
      ],
      expr: [
        [/-?\}\}/, { token: 'delimiter.bracket', next: '@pop' }],
        { include: '@inner' },
      ],
      stmt: [
        [/-?%\}/, { token: 'delimiter.bracket', next: '@pop' }],
        [/\b(if|elif|else|endif|for|endfor|in|not|and|or|is|set|filter|endfilter|macro|endmacro)\b/, 'keyword'],
        { include: '@inner' },
      ],
      inner: [
        [/"[^"]*"|'[^']*'/, 'string'],
        [/\d+(\.\d+)?/, 'number'],
        [/[a-zA-Z_]\w*/, 'variable'],
        [/[|.()[\],:=<>!+\-*/]/, 'operator'],
        [/\s+/, ''],
      ],
    },
  })
}

/**
 * Monaco wrapper. Uncontrolled after mount: `value` seeds the editor and is only
 * pushed in again when it changes from outside (not as the echo of our own edit),
 * so the debounced round-trip through the store never clobbers fresh keystrokes.
 */
const CodeEditor = forwardRef<CodeEditorHandle, Props>(function CodeEditor(
  { value, language, onChange, height = 160, readOnly = false },
  ref,
) {
  const editorRef = useRef<Parameters<OnMount>[0] | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const pending = useRef<string | null>(null)
  const lastEmitted = useRef(value)
  const onChangeRef = useRef(onChange)
  useEffect(() => {
    onChangeRef.current = onChange
  }, [onChange])

  const flush = () => {
    if (timer.current !== null) clearTimeout(timer.current)
    timer.current = null
    if (pending.current === null) return
    const next = pending.current
    pending.current = null
    lastEmitted.current = next
    onChangeRef.current(next)
  }

  const schedule = (next: string) => {
    pending.current = next
    if (timer.current !== null) clearTimeout(timer.current)
    timer.current = setTimeout(flush, DEBOUNCE_MS)
  }

  useEffect(() => flush, []) // emit the last edit when the editor unmounts

  useEffect(() => {
    const editor = editorRef.current
    if (value === lastEmitted.current || pending.current !== null) return
    lastEmitted.current = value
    if (editor && editor.getValue() !== value) editor.setValue(value)
  }, [value])

  useImperativeHandle(ref, () => ({
    insert: (text) => {
      const editor = editorRef.current
      if (!editor) {
        schedule((pending.current ?? lastEmitted.current) + text)
        flush()
        return
      }
      const selection = editor.getSelection()
      if (selection) editor.executeEdits('chip', [{ range: selection, text, forceMoveMarkers: true }])
      editor.focus()
    },
  }))

  return (
    <div className="code-editor">
      <Editor
        height={height}
        theme="vs-dark"
        language={language}
        defaultValue={value}
        options={readOnly ? READ_ONLY_OPTIONS : OPTIONS}
        beforeMount={registerJinja}
        onMount={(editor) => (editorRef.current = editor)}
        onChange={(v) => schedule(v ?? '')}
      />
    </div>
  )
})

export default CodeEditor
