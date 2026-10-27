import { ApiError, api } from '../api/client'
import { useToasts } from '../store/toasts'
import type { Workflow } from '../types'

/** Page navigation, behind an object so tests can replace it (jsdom cannot navigate). */
export const nav = {
  go: (url: string) => window.location.assign(url),
}

/** Opens a workflow in this tab, the way a fresh page load does. */
export function openWorkflow(slug: string) {
  nav.go(`/?workflow=${encodeURIComponent(slug)}`)
}

const toast = (text: string) => useToasts.getState().push(text)

export async function newWorkflow(): Promise<void> {
  const name = window.prompt('Name of the new workflow')?.trim()
  if (!name) return
  try {
    openWorkflow((await api.createWorkflow(name)).slug)
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) toast(`A workflow named "${name}" already exists.`)
    else toast(`Could not create the workflow: ${err instanceof Error ? err.message : String(err)}`)
  }
}

/** The browser's file picker; must be called from a click. Null when nothing is chosen. */
export function chooseWorkflowFile(): Promise<File | null> {
  return new Promise((resolve) => {
    const input = document.createElement('input')
    input.type = 'file'
    input.accept = '.json,application/json'
    input.addEventListener('change', () => resolve(input.files?.[0] ?? null))
    input.addEventListener('cancel', () => resolve(null))
    input.click()
  })
}

function issueText(detail: unknown): string {
  const issues = (detail as { issues?: { message?: string }[] } | null)?.issues ?? []
  return issues.map((i) => i.message).filter(Boolean).join('; ')
}

/** Stores the file as a new workflow (under a free name) and opens it. */
export async function openWorkflowFile(file: File): Promise<void> {
  let doc: unknown
  try {
    doc = JSON.parse(await file.text())
  } catch {
    toast(`${file.name} is not a workflow file.`)
    return
  }
  try {
    openWorkflow((await api.importWorkflow(doc)).slug)
  } catch (err) {
    if (err instanceof ApiError && err.status === 400) toast(`${file.name} has errors: ${issueText(err.detail)}`)
    else if (err instanceof ApiError && err.status === 422) toast(`${file.name} is not a workflow file.`)
    else toast(`Could not open ${file.name}: ${err instanceof Error ? err.message : String(err)}`)
  }
}

export async function openWorkflowFromDisk(): Promise<void> {
  const file = await chooseWorkflowFile()
  if (file) await openWorkflowFile(file)
}

/**
 * Deletes the user's file for `slug` after asking, then opens what is left: the example it was a
 * copy of, else the most recently edited workflow. A shipped example has no file of the user's.
 */
export async function deleteWorkflow(slug: string): Promise<void> {
  try {
    const rows = await api.workflows()
    const row = rows.find((r) => r.slug === slug)
    if (!row) return
    if (row.source === 'example') {
      toast(`"${row.name}" is a shipped example; there is nothing of yours to delete.`)
      return
    }
    const question = row.has_example
      ? `Delete your copy of "${row.name}"? The example comes back as it shipped.`
      : `Delete "${row.name}"? This cannot be undone.`
    if (!window.confirm(question)) return
    await api.deleteWorkflow(slug)
    const next = row.has_example ? slug : rows.find((r) => r.slug !== slug)?.slug
    if (next) openWorkflow(next)
    else nav.go('/')
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) toast('Stop the operator and the run before deleting the workflow.')
    else toast(`Could not delete the workflow: ${err instanceof Error ? err.message : String(err)}`)
  }
}

/** Downloads the workflow as it is on screen, as <slug>.json. */
export function exportWorkflow(wf: Workflow) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(wf, null, 2)], { type: 'application/json' }))
  const a = document.createElement('a')
  a.href = url
  a.download = `${wf.slug}.json`
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 0)
}
