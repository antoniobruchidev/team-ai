// Bundles Monaco from node_modules (no CDN) so the editor works offline.
import { loader } from '@monaco-editor/react'
import * as monaco from 'monaco-editor'
import editorWorker from 'monaco-editor/editor/editor.worker?worker'
import jsonWorker from 'monaco-editor/language/json/json.worker?worker'

self.MonacoEnvironment = {
  // python and jinja need only the base editor worker
  getWorker: (_id: string, label: string) => (label === 'json' ? new jsonWorker() : new editorWorker()),
}

loader.config({ monaco })
