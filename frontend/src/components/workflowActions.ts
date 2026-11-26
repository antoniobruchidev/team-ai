import { ApiError, api } from '../api/client'
import { initialRunData, isLive, useRun } from '../store/run'
import { useToasts } from '../store/toasts'
import { useWorkflow } from '../store/workflow'
import type { Workflow, WorkflowListItem } from '../types'

/** Page navigation, behind an object so tests can replace it (jsdom cannot navigate). */
export const nav = {
  go: (url: string) => window.location.assign(url),
}

/** Opens a workflow in this tab, the way a fresh page load does. */
export function openWorkflow(slug: string) {
  nav.go(`/?workflow=${encodeURIComponent(slug)}`)
}

/** Shows a run on the canvas: in place for the workflow on screen, else by loading its workflow with the run. */
export async function openRun(slug: string, runId: string): Promise<void> {
  if (useWorkflow.getState().workflow?.slug === slug) await useRun.getState().attach(runId)
  else nav.go(`/?workflow=${encodeURIComponent(slug)}&run=${encodeURIComponent(runId)}`)
}

/** A workflow with a live operator or run: the picker lists these first. */
export const isLiveWorkflow = (w: WorkflowListItem): boolean => w.operator || w.run !== null

/** The picker's visible order: the workflows with a live operator or run first, then the rest. */
export function pickerOrder(rows: WorkflowListItem[]): WorkflowListItem[] {
  return [...rows.filter(isLiveWorkflow), ...rows.filter((w) => !isLiveWorkflow(w))]
}

/**
 * The neighbour of `current` in the picker's order (pickerOrder): the next for step 1, the
 * previous for -1. Null at either end (no wrap) and when `current` is not listed.
 */
export async function stepWorkflow(current: string, step: 1 | -1): Promise<string | null> {
  const rows = pickerOrder(await api.workflows())
  const at = rows.findIndex((r) => r.slug === current)
  return at < 0 ? null : (rows[at + step]?.slug ?? null)
}

/**
 * Opens a workflow in place, without a page load (a body move changes workflow with the camera
 * on): the editor, the address and the run list follow, a run still in progress is attached.
 * Edits waiting for autosave are saved first; when they cannot be, nothing changes.
 */
export async function switchWorkflow(slug: string): Promise<boolean> {
  const edits = useWorkflow.getState()
  if (edits.dirty) {
    await edits.save()
    if (useWorkflow.getState().dirty) return false
  }
  await useWorkflow.getState().open(slug)
  const params = new URLSearchParams(window.location.search)
  params.set('workflow', slug)
  params.delete('run')
  window.history.replaceState(null, '', `${window.location.pathname}?${params}`)
  const run = useRun.getState()
  run.detach()
  useRun.setState({ ...initialRunData() })
  try {
    await run.loadRuns(slug)
    const latest = useRun.getState().runs[0]
    if (latest && isLive(latest.status)) await run.attach(latest.id)
  } catch {
    // run history is optional; the editor still works
  }
  return true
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

/** Moves the heard marks of the phone's replies (phone/Replies.tsx) to the renamed slug. */
function moveHeard(from: string, to: string) {
  try {
    const heard = localStorage.getItem(`harness.heard.${from}`)
    if (heard !== null) localStorage.setItem(`harness.heard.${to}`, heard)
    localStorage.removeItem(`harness.heard.${from}`)
  } catch {
    // storage blocked: the replies only buzz again
  }
}

export async function renameWorkflow(slug: string): Promise<void> {
  try {
    const row = (await api.workflows()).find((r) => r.slug === slug)
    if (!row) return
    if (row.source === 'example' || row.has_example) {
      toast(`"${row.name}" is a shipped example and cannot be renamed.`)
      return
    }
    const name = window.prompt('New name of the workflow', row.name)?.trim()
    if (!name || name === row.name) return
    const edits = useWorkflow.getState()
    if (edits.dirty && edits.workflow?.slug === slug) {
      await edits.save() // an edit still waiting for autosave would land on the old slug
      if (useWorkflow.getState().dirty) {
        toast('Could not save the workflow before renaming it.')
        return
      }
    }
    try {
      const { workflow, warnings } = await api.renameWorkflow(slug, name)
      if (workflow.slug !== slug) moveHeard(slug, workflow.slug)
      if (warnings.length) window.alert(warnings.join('\n'))
      openWorkflow(workflow.slug)
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        if (err.detail === 'stop the operator and the run first') toast('Stop the operator and the run before renaming the workflow.')
        else if (String(err.detail).startsWith('a deleted workflow')) toast(`A deleted workflow named "${name}" left its history; pick another name.`)
        else toast(`A workflow named "${name}" already exists.`)
      } else throw err
    }
  } catch (err) {
    toast(`Could not rename the workflow: ${err instanceof Error ? err.message : String(err)}`)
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
