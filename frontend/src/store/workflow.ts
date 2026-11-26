import { create } from 'zustand'
import { ApiError, api, type BoxData } from '../api/client'
import { connectWorkflow, type RunConnection } from '../api/ws'
import type {
  BoxAgent,
  InnerGraph,
  NodeTypeInfo,
  PortInfo,
  ValidationIssue,
  WfEdge,
  WfNode,
  Workflow,
  WorkflowChanged,
} from '../types'
import { isBox } from './flow'
import { deepEqual, mergeWorkflows, nodeChanged } from './merge'
import { useToasts } from './toasts'

export interface NodePorts {
  inputs: PortInfo[]
  outputs: PortInfo[]
}

export interface Position {
  x: number
  y: number
}

export interface EdgeRequest {
  source: string
  source_port: string
  target: string
  target_port: string
}

export interface WorkflowState {
  registry: NodeTypeInfo[]
  workflow: Workflow | null
  /** Mirrors `workflow.revision`: the last server revision this canvas has merged. */
  revision: number
  issues: ValidationIssue[]
  selectedId: string | null
  dirty: boolean
  saving: boolean
  portsByNode: Record<string, NodePorts>
  /** There is an edit of this canvas to undo. */
  canUndo: boolean
  /** Puts the workflow back as it was before the last edit made here (Ctrl+Z, the Undo button or
   *  move). Edits by others, a group or ungroup, and opening a workflow clear what can be undone. */
  undo: () => void
  loadRegistry: () => Promise<void>
  /** Re-reads which nodes' code waits for approval and updates their notices. */
  refreshWaiting: () => Promise<void>
  /** After a proposal is decided: new library types and newly approved code. */
  followApprovals: () => Promise<void>
  open: (slug: string) => Promise<void>
  addNode: (type: string, position: Position) => string
  removeNode: (id: string) => void
  /** A copy beside the original, without its edges; null for goal and operator (one each). */
  duplicateNode: (id: string) => string | null
  moveNode: (id: string, position: Position) => void
  updateConfig: (id: string, patch: Record<string, unknown>) => void
  /** Changes a node's type in place (id, position and wires whose ports exist stay); `config` defaults to its own. */
  retypeNode: (id: string, type: string, config?: Record<string, unknown>) => void
  setTitle: (id: string, title: string) => void
  setNotes: (id: string, notes: string) => void
  /** Gives a box its agent, or (null) removes it; saved with the workflow like any node edit. */
  setAgent: (id: string, agent: BoxAgent | null) => void
  /** Removes the agent of a box inside groups, by its path id (`outer.inner`), through each group's
   * config; works while a box is open. False when a step of the path is not a group or has no agent. */
  removeInnerAgent: (path: string) => boolean
  /** True exactly when `connect(edge)` would add an edge now; changes nothing. */
  canConnect: (edge: EdgeRequest) => boolean
  connect: (edge: EdgeRequest) => boolean
  removeEdge: (id: string) => void
  toggleBack: (id: string) => void
  select: (id: string | null) => void
  save: () => Promise<void>
  /** Saves pending edits, then has the backend put these nodes in one box; a refusal goes to `issues`. */
  group: (ids: string[]) => Promise<void>
  /** Saves pending edits, then has the backend put a box's inner nodes back on the canvas. */
  ungroup: (id: string) => Promise<void>
  applyRemote: (m: WorkflowChanged) => void
  /** The boxes drilled into, outermost first, each id inside the box before it; empty on the canvas.
   * While a box is open the workflow is read-only: every edit action above does nothing. */
  openPath: string[]
  /** What the backend read for each open box, by its path joined with `.` (`outer.inner`). */
  openBoxes: Record<string, BoxData>
  /** Opens box `id` of the current level (the canvas, or the open box's inside). */
  openBox: (id: string) => Promise<void>
  /** Goes back to `depth` boxes deep: 0 is the canvas. */
  closeBox: (depth: number) => void
}

const SAVE_DEBOUNCE_MS = 500
export const GROUP_TITLE = 'Group' // a new box's title; the owner renames it like any node
/** Edits kept for undo. */
export const UNDO_LIMIT = 100
/** Edits of one field closer together than this are one undo step. */
export const UNDO_MERGE_MS = 1000
const CONFLICT_RETRY_MS = 2000 // after two 409s in a row: back off, then save the merge again
const PORTS_DEBOUNCE_MS = 300

export const TOOL_OUT = 'tool'
export const TOOL_IN = 'tools'

/** Whether a dragged connection joins like with like: a tool handle only meets a tools handle. */
export function isValidToolConnection(c: { sourceHandle?: string | null; targetHandle?: string | null }): boolean {
  return (c.sourceHandle === TOOL_OUT) === (c.targetHandle === TOOL_IN)
}

/** Whether tool edges lead from `from` to `to` (connecting `to` as a tool of `from` would close a cycle). */
function reachesByTool(edges: WfEdge[], from: string, to: string): boolean {
  const seen = new Set<string>()
  const todo = [from]
  while (todo.length) {
    const id = todo.pop()!
    if (id === to) return true
    if (seen.has(id)) continue
    seen.add(id)
    for (const e of edges) if (e.kind === 'tool' && e.source === id) todo.push(e.target)
  }
  return false
}

export function isBackEdge(edge: WfEdge, workflow: Workflow): boolean {
  if (edge.kind === 'tool') return false
  if (edge.back) return true
  const src = workflow.nodes.find((n) => n.id === edge.source)
  return src?.type === 'loop' && edge.source_port === 'retry'
}

function schemaDefaults(info: NodeTypeInfo | undefined): Record<string, unknown> {
  const props = (info?.config_schema.properties ?? {}) as Record<string, { default?: unknown }>
  const config: Record<string, unknown> = {}
  for (const [key, prop] of Object.entries(props)) {
    if (prop && 'default' in prop) config[key] = structuredClone(prop.default)
  }
  return config
}

const label = (n: WfNode) => n.title || n.id

/** A copy of `node` with no box agent on it or on any box inside it (a group's `config.nodes`, at any
 * depth): an agent is the owner's choice for one box, never carried to a copy. */
export function withoutAgents(node: WfNode): WfNode {
  const strip = (n: WfNode): WfNode => {
    const { agent: _a, ...rest } = n
    const inner = rest.type === 'group' ? rest.config?.nodes : undefined
    return Array.isArray(inner) ? { ...rest, config: { ...rest.config, nodes: inner.map(strip) } } : rest
  }
  return strip(structuredClone(node))
}

const withoutAgent = (n: WfNode): WfNode => {
  const { agent: _a, ...rest } = n
  return rest
}

/** `nodes` with the agent of the node at `parts` (ids, each inside the group before it) removed;
 * null when a step is missing or not a group, or that node has no agent. */
function withoutAgentAt(nodes: WfNode[], parts: string[]): WfNode[] | null {
  const [id, ...more] = parts
  const node = nodes.find((n) => n.id === id)
  if (!node) return null
  let changed: WfNode
  if (!more.length) {
    if (!node.agent) return null
    changed = withoutAgent(node)
  } else {
    const inner = node.type === 'group' ? node.config.nodes : undefined
    if (!Array.isArray(inner)) return null
    const nested = withoutAgentAt(inner as WfNode[], more)
    if (!nested) return null
    changed = { ...node, config: { ...node.config, nodes: nested } }
  }
  return nodes.map((n) => (n === node ? changed : n))
}

/** The id path of the open box as the backend and run events spell it: `outer.inner`. */
export const BOX_SEP = '.'
export const boxKey = (path: string[]) => path.join(BOX_SEP)

/** A node by its run id: a canvas id, or a path `<box>.<inner>` read through each group's inside
 * and, for a published box, the inside the canvas read when it was opened. Undefined when unknown. */
export function findNode(wf: Workflow | null | undefined, openBoxes: Record<string, BoxData>, id: string): WfNode | undefined {
  const parts = id.split(BOX_SEP)
  let nodes = wf?.nodes
  for (let i = 0; ; i++) {
    const node = nodes?.find((n) => n.id === parts[i])
    if (!node || i === parts.length - 1) return node
    const inside = node.type === 'group' ? (node.config as unknown as InnerGraph) : openBoxes[boxKey(parts.slice(0, i + 1))]?.graph
    nodes = inside?.nodes
  }
}

/** What a breadcrumb calls a box: its registry name when published, its title otherwise. */
export const boxName = (id: string, box: BoxData | undefined) =>
  box ? (box.published ? (box.registry_name ?? box.type) : box.title || id) : id

/**
 * One line naming what `after` changed relative to `before`, e.g. `added LLM call "x"`. Edges of
 * added or removed nodes are implied by the node and not listed; more than three changes, or none
 * that can be named, read `changed the graph`.
 */
export function describeChange(before: Workflow, after: Workflow, registry: NodeTypeInfo[]): string {
  const was = new Map(before.nodes.map((n) => [n.id, n]))
  const now = new Map(after.nodes.map((n) => [n.id, n]))
  const nodeLabel = (id: string) => {
    const n = now.get(id) ?? was.get(id)
    return n ? label(n) : id
  }
  const parts: string[] = []
  for (const n of after.nodes) {
    const old = was.get(n.id)
    if (!old) {
      const typeTitle = registry.find((t) => t.name === n.type)?.title ?? n.type
      parts.push(`added ${typeTitle} "${label(n)}"`)
    } else if (nodeChanged(old, n)) parts.push(`changed node "${label(n)}"`)
  }
  for (const n of before.nodes) if (!now.has(n.id)) parts.push(`removed node "${label(n)}"`)
  const steady = (e: WfEdge) =>
    was.has(e.source) && was.has(e.target) && now.has(e.source) && now.has(e.target)
  const oldEdges = new Set(before.edges.map((e) => e.id))
  const newEdges = new Set(after.edges.map((e) => e.id))
  for (const e of after.edges)
    if (!oldEdges.has(e.id) && steady(e)) parts.push(`connected ${nodeLabel(e.source)} → ${nodeLabel(e.target)}`)
  for (const e of before.edges)
    if (!newEdges.has(e.id) && steady(e))
      parts.push(`disconnected ${nodeLabel(e.source)} → ${nodeLabel(e.target)}`)
  if (parts.length === 0 || parts.length > 3) return 'changed the graph'
  return parts.join(', ')
}

function newId(type: string, taken: Set<string>): string {
  let id: string
  do {
    id = `${type}-${Math.random().toString(36).slice(2, 7)}`
  } while (taken.has(id))
  return id
}

/**
 * The edge's port on `nodeId` that `ports` no longer has, or null when the edge is fine or does
 * not touch that node. Only the refreshed node's own side is judged: the other endpoint's ports may
 * still be the static registry defaults (config-derived ports arrive per node, asynchronously), and
 * that node prunes its own edges when its refresh lands.
 */
function vanishedPort(e: WfEdge, nodeId: string, ports: NodePorts): string | null {
  if (e.kind === 'tool') return null // tool handles are fixed on the card, not config-derived ports
  if (e.target === nodeId && !ports.inputs.some((p) => p.name === e.target_port)) return e.target_port
  if (e.source === nodeId && !ports.outputs.some((p) => p.name === e.source_port)) return e.source_port
  return null
}

/** The edges whose port on `nodeId` still exists, and one warning per edge dropped. */
function dropVanishedEdges(edges: WfEdge[], nodeId: string, ports: NodePorts) {
  const pruned: ValidationIssue[] = []
  const kept = edges.filter((e) => {
    const port = vanishedPort(e, nodeId, ports)
    if (port === null) return true
    pruned.push({
      level: 'warning',
      message: `removed edge ${e.id}: port ${port} no longer exists`,
      node_id: null,
      edge_id: e.id,
    })
    return false
  })
  return { kept, pruned }
}

const WAITS = 'code waits for' // the backend's warning on a node whose code is not approved
const waitsIssue = (nodeId: string): ValidationIssue => ({
  level: 'warning',
  node_id: nodeId,
  edge_id: null,
  message: "code waits for the owner's approval: propose it",
})

// Client-side warnings (spec section 13: pruned edges) kept across saves until the next open.
let localIssues: ValidationIssue[] = []
let saveTimer: ReturnType<typeof setTimeout> | null = null
let saveChain: Promise<void> = Promise.resolve() // serializes PUTs so they land in order
let editSeq = 0 // bumps on every edit; lets save() know whether it saved the latest state
/** The workflow before each edit made here, newest last; at most UNDO_LIMIT. */
let undoStack: Workflow[] = []
/** The last edit's merge key and time: typing into one field is one step. */
let lastStep: { key: string; at: number } | null = null
const portsSeq: Record<string, number> = {} // latest ports request per node
const portsTimers: Record<string, ReturnType<typeof setTimeout>> = {} // pending refresh per node
// The last document the server acknowledged (open, a successful PUT, a 409 or a remote change):
// the common ancestor for three-way merges.
let baseline: Workflow | null = null
let inFlight: Workflow | null = null // the document a PUT is carrying right now
let liveSync: RunConnection | null = null
// The slug of a group or ungroup the backend is making for this canvas: its echo is ours.
let serverEdit: string | null = null

function cancelPortsRefresh(id?: string) {
  for (const key of id === undefined ? Object.keys(portsTimers) : [id]) {
    clearTimeout(portsTimers[key])
    delete portsTimers[key]
  }
}

function cancelPendingSave() {
  if (saveTimer !== null) clearTimeout(saveTimer)
  saveTimer = null
}

/** After a live-sync drop the stream has no replay: fetch the document and apply it if newer. */
async function resync(slug: string): Promise<void> {
  try {
    const { workflow } = await api.workflow(slug)
    const s = useWorkflow.getState()
    if (s.workflow?.slug !== slug || workflow.revision <= s.revision) return
    s.applyRemote({ type: 'workflow_changed', revision: workflow.revision, by: 'operator', workflow })
  } catch {
    // the next change or save catches up
  }
}

export const useWorkflow = create<WorkflowState>()((set, get) => {
  /** Inside an open box nothing edits the workflow. */
  const locked = () => get().openPath.length > 0

  /** Re-reads every open box after the workflow changed; closes back to the last one still a box. */
  const reloadBoxes = async () => {
    const slug = get().workflow?.slug
    const path = get().openPath
    if (!slug || !path.length) return
    const read = await Promise.all(
      path.map((_, i) => api.box(slug, boxKey(path.slice(0, i + 1))).catch(() => null)),
    )
    if (get().workflow?.slug !== slug || boxKey(get().openPath) !== boxKey(path)) return
    const gone = read.findIndex((b) => b === null)
    const openBoxes: Record<string, BoxData> = {}
    read.forEach((b, i) => {
      if (b && (gone === -1 || i < gone)) openBoxes[boxKey(path.slice(0, i + 1))] = b
    })
    set({ openBoxes })
    if (gone !== -1) get().closeBox(gone)
  }
  const portsOf = (id: string): NodePorts | undefined => {
    const known = get().portsByNode[id]
    if (known) return known
    const node = get().workflow?.nodes.find((n) => n.id === id)
    const info = node && get().registry.find((t) => t.name === node.type)
    return info ? { inputs: info.inputs, outputs: info.outputs } : undefined
  }

  /** A tool edge: `tool` handle into a `tools` handle of a node type that accepts tools. */
  const toolEdgeFor = (req: EdgeRequest): WfEdge | null => {
    const wf = get().workflow
    if (!wf || req.source_port !== TOOL_OUT || req.target_port !== TOOL_IN) return null
    const src = wf.nodes.find((n) => n.id === req.source)
    const tgt = wf.nodes.find((n) => n.id === req.target)
    if (!src || !tgt || src.id === tgt.id) return null
    if (src.type === 'goal' || src.type === 'operator') return null
    if (!get().registry.find((t) => t.name === tgt.type)?.accepts_tools) return null
    const id = `${req.source}:${req.source_port}->${req.target}:${req.target_port}`
    if (wf.edges.some((e) => e.id === id)) return null
    if (reachesByTool(wf.edges, req.target, req.source)) return null
    return { id, ...req, kind: 'tool', back: false }
  }

  /** The edge `connect` would add for this request right now, or null. No side effects. */
  const edgeFor = (req: EdgeRequest): WfEdge | null => {
    const wf = get().workflow
    if (!wf || locked()) return null
    if (req.source_port === TOOL_OUT || req.target_port === TOOL_IN) return toolEdgeFor(req)
    const src = portsOf(req.source)?.outputs.find((p) => p.name === req.source_port)
    const tgt = portsOf(req.target)?.inputs.find((p) => p.name === req.target_port)
    if (!src || !tgt) return null
    const anyOk = src.type !== 'storage' && tgt.type !== 'storage'
    if (src.type !== tgt.type && !(anyOk && (src.type === 'any' || tgt.type === 'any'))) return null
    const id = `${req.source}:${req.source_port}->${req.target}:${req.target_port}`
    if (wf.edges.some((e) => e.id === id)) return null
    const edge: WfEdge = { id, ...req, kind: 'data', back: false }
    // Like the backend (graph.validate), back-edges never count toward fan-in.
    const forwardTaken = wf.edges.some(
      (e) => e.target === req.target && e.target_port === req.target_port && !isBackEdge(e, wf),
    )
    if (forwardTaken && !tgt.many && !isBackEdge(edge, wf)) return null
    return edge
  }

  const scheduleSave = (delayMs = SAVE_DEBOUNCE_MS) => {
    cancelPendingSave()
    saveTimer = setTimeout(() => {
      saveTimer = null
      void get().save()
    }, delayMs)
  }

  /**
   * `step`: undefined, a step of its own; a key, merged into the last step when that had the same
   * key less than UNDO_MERGE_MS ago; null, no step (a consequence of the edit before it).
   */
  const edit = (fn: (wf: Workflow) => Workflow, step?: string | null) => {
    const wf = get().workflow
    if (!wf) return
    editSeq++
    if (step !== null) {
      const now = Date.now()
      const merge = step !== undefined && lastStep?.key === step && now - lastStep.at < UNDO_MERGE_MS
      if (!merge) {
        undoStack.push(wf)
        if (undoStack.length > UNDO_LIMIT) undoStack.shift()
      }
      lastStep = step === undefined ? null : { key: step, at: now }
    }
    set({ workflow: fn(wf), dirty: true, canUndo: undoStack.length > 0 })
    scheduleSave()
  }

  const clearUndo = () => {
    undoStack = []
    lastStep = null
    if (get().canUndo) set({ canUndo: false })
  }

  const patchNode = (id: string, patch: Partial<Pick<WfNode, 'title' | 'notes'>>) => {
    if (locked()) return
    const node = get().workflow?.nodes.find((n) => n.id === id)
    if (!node || Object.entries(patch).every(([k, v]) => node[k as keyof WfNode] === v)) return
    edit((w) => ({ ...w, nodes: w.nodes.map((n) => (n.id === id ? { ...n, ...patch } : n)) }), `${id}:${Object.keys(patch).join()}`)
  }

  const refreshPorts = async (node: WfNode) => {
    const seq = (portsSeq[node.id] = (portsSeq[node.id] ?? 0) + 1)
    let ports: NodePorts
    try {
      ports = await api.ports(node.type, node.config)
    } catch {
      return // invalid config or unknown type: keep the previous ports
    }
    if (portsSeq[node.id] !== seq) return // a newer request superseded this one
    const wf = get().workflow
    if (!wf || !wf.nodes.some((n) => n.id === node.id)) return
    set({ portsByNode: { ...get().portsByNode, [node.id]: ports } })
    const { kept, pruned } = dropVanishedEdges(wf.edges, node.id, ports)
    if (pruned.length) {
      localIssues = [...localIssues, ...pruned]
      set({ issues: [...get().issues, ...pruned] })
      edit((w) => ({ ...w, edges: kept }), null) // part of the config edit that caused it
    }
  }

  // Trailing debounce per node: config edits arrive per keystroke.
  const schedulePortsRefresh = (id: string) => {
    cancelPortsRefresh(id)
    portsTimers[id] = setTimeout(() => {
      delete portsTimers[id]
      const node = get().workflow?.nodes.find((n) => n.id === id)
      if (node) void refreshPorts(node)
    }, PORTS_DEBOUNCE_MS)
  }

  /** Records a document the server saved: newer revisions only (a late PUT reply loses). */
  const adoptSaved = (saved: Workflow) => {
    const wf = get().workflow
    if (!wf || saved.revision <= get().revision) return
    baseline = saved
    set({ workflow: { ...wf, revision: saved.revision }, revision: saved.revision })
  }

  /**
   * Merges a newer server document into `local` against the baseline and makes it current,
   * keeping view state: the selection (if its node survived) and ports of untouched nodes.
   */
  const adoptRemote = (local: Workflow, remote: Workflow) => {
    // undoing past someone else's change (or a group) would undo theirs too
    clearUndo()
    const prev = get().workflow
    const merged = baseline ? mergeWorkflows(baseline, local, remote) : remote
    baseline = remote
    const kept = new Set(merged.nodes.map((n) => n.id))
    const portsByNode = { ...get().portsByNode }
    for (const id of Object.keys(portsByNode)) {
      if (kept.has(id)) continue
      delete portsByNode[id]
      cancelPortsRefresh(id)
    }
    const selectedId = get().selectedId
    set({
      workflow: merged,
      revision: merged.revision,
      portsByNode,
      selectedId: selectedId !== null && kept.has(selectedId) ? selectedId : null,
    })
    const old = new Map((prev?.nodes ?? []).map((n) => [n.id, n]))
    for (const n of merged.nodes) {
      const o = old.get(n.id)
      if (!o || !deepEqual(o.config, n.config)) void refreshPorts(n)
    }
  }

  /** One PUT of the current document. `conflict`: a 409 was merged and the save should retry. */
  const sendOnce = async (): Promise<'ok' | 'conflict' | 'failed'> => {
    const wf = get().workflow
    if (!wf) return 'failed'
    const seq = editSeq
    inFlight = wf
    try {
      const res = await api.saveWorkflow(wf)
      adoptSaved(res.workflow)
      set({ issues: [...res.issues, ...localIssues], dirty: editSeq !== seq })
      return 'ok'
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        const remote = (err.detail as { workflow?: Workflow } | null)?.workflow
        if (remote) {
          // A newer change may already have arrived over the socket; an older body would roll it back.
          if (remote.revision > get().revision) adoptRemote(get().workflow ?? wf, remote)
          set({ dirty: true })
          return 'conflict'
        }
      }
      if (err instanceof ApiError && (err.status === 400 || err.status === 403)) {
        // A refusal in words (an unknown profile, an agent only the owner may set) is shown as an
        // issue; it is not retried until the next edit.
        const detail = err.detail as { issues?: ValidationIssue[] } | string | null
        const found =
          typeof detail === 'string'
            ? [{ level: 'error' as const, message: `Not saved: ${detail}`, node_id: null, edge_id: null }]
            : (detail?.issues ?? [])
        set({ issues: [...found, ...localIssues] })
      }
      set({ dirty: true })
      return 'failed'
    } finally {
      inFlight = null
    }
  }

  const putWorkflow = async () => {
    if (!get().workflow) return
    set({ saving: true })
    try {
      if ((await sendOnce()) === 'conflict' && (await sendOnce()) === 'conflict') {
        useToasts.getState().push('Could not save: the graph changed again')
        // The merged document is only in memory: keep trying, or a reload would lose it.
        // An edit meanwhile reschedules sooner; open() cancels it.
        if (saveTimer === null) scheduleSave(CONFLICT_RETRY_MS)
      }
    } finally {
      set({ saving: false })
    }
  }

  /**
   * A backend edit of the saved workflow (group, ungroup): pending edits are saved first, then the
   * returned document replaces the canvas. A 400's detail shows in the issues.
   */
  const editOnServer = async (call: (slug: string) => Promise<{ workflow: Workflow }>) => {
    const slug = get().workflow?.slug
    if (!slug || locked()) return
    if (get().dirty || saveTimer !== null) {
      await get().save()
      if (get().dirty) return // not saved: the backend would edit an older document
    }
    if (get().workflow?.slug !== slug) return
    const seq = editSeq // edits made while the backend works are merged in, not overwritten
    let next: Workflow
    serverEdit = slug
    try {
      next = (await call(slug)).workflow
    } catch (err) {
      if (err instanceof ApiError && err.status === 400) {
        const detail = err.detail as { issues?: ValidationIssue[] } | string | null
        const found =
          typeof detail === 'string'
            ? [{ level: 'error' as const, message: detail, node_id: null, edge_id: null }]
            : (detail?.issues ?? [])
        set({ issues: [...get().issues, ...found] })
      } else useToasts.getState().push(err instanceof Error ? err.message : String(err))
      return
    } finally {
      serverEdit = null
    }
    const wf = get().workflow
    if (!wf || wf.slug !== slug) return
    // Its echo over the socket may have been adopted already; a newer remote change wins anyway.
    if (next.revision > get().revision) adoptRemote(wf, next)
    const edited = editSeq !== seq
    const kept = new Set((get().workflow?.nodes ?? []).map((n) => n.id))
    set({ dirty: edited, issues: get().issues.filter((i) => i.node_id === null || kept.has(i.node_id)) })
    if (edited && saveTimer === null) scheduleSave()
    await get().refreshWaiting()
  }

  return {
    registry: [],
    workflow: null,
    revision: 0,
    issues: [],
    selectedId: null,
    dirty: false,
    saving: false,
    portsByNode: {},
    canUndo: false,
    openPath: [],
    openBoxes: {},

    undo: () => {
      const wf = get().workflow
      if (!wf || locked() || !undoStack.length) return
      const prev = undoStack.pop()!
      lastStep = null
      editSeq++
      const restored: Workflow = { ...prev, revision: wf.revision }
      const now = new Map(wf.nodes.map((n) => [n.id, n]))
      const kept = new Set(restored.nodes.map((n) => n.id))
      const portsByNode = Object.fromEntries(Object.entries(get().portsByNode).filter(([id]) => kept.has(id)))
      const selectedId = get().selectedId
      set({
        workflow: restored,
        dirty: true,
        canUndo: undoStack.length > 0,
        portsByNode,
        selectedId: selectedId !== null && kept.has(selectedId) ? selectedId : null,
      })
      scheduleSave()
      for (const n of restored.nodes) {
        const o = now.get(n.id)
        if (!portsByNode[n.id] || !o || o.type !== n.type || !deepEqual(o.config, n.config)) void refreshPorts(n)
      }
    },

    loadRegistry: async () => {
      set({ registry: await api.nodes() })
    },

    refreshWaiting: async () => {
      const slug = get().workflow?.slug
      if (!slug) return
      let nodes: string[]
      try {
        nodes = (await api.workflowWaiting(slug)).nodes
      } catch {
        return // the next save or change catches up
      }
      if (get().workflow?.slug !== slug) return
      const rest = get().issues.filter((i) => !i.message.startsWith(WAITS))
      set({ issues: [...rest, ...nodes.map(waitsIssue)] })
    },

    followApprovals: async () => {
      await Promise.all([get().loadRegistry().catch(() => {}), get().refreshWaiting()])
    },

    open: async (slug) => {
      cancelPendingSave()
      clearUndo()
      cancelPortsRefresh()
      localIssues = []
      const { workflow, issues } = await api.workflow(slug)
      baseline = workflow
      inFlight = null
      set({
        workflow,
        revision: workflow.revision,
        issues,
        selectedId: null,
        dirty: false,
        saving: false,
        portsByNode: {},
        openPath: [],
        openBoxes: {},
      })
      liveSync?.close() // after the await, so only the latest open() keeps a socket
      liveSync = connectWorkflow(
        slug,
        (m) => get().applyRemote(m),
        (reason) => {
          if (reason === 'gave_up') useToasts.getState().push('Lost live sync with the graph; reload to resync')
        },
        () => void resync(slug),
      )
      await Promise.all(workflow.nodes.map(refreshPorts))
    },

    addNode: (type, position) => {
      const wf = get().workflow
      if (!wf) throw new Error('no workflow open')
      if (locked()) throw new Error('a box is open: its inside is read-only')
      const id = newId(type, new Set(wf.nodes.map((n) => n.id)))
      const node: WfNode = {
        id,
        type,
        title: '',
        position: { x: position.x, y: position.y },
        config: schemaDefaults(get().registry.find((t) => t.name === type)),
      }
      edit((w) => ({ ...w, nodes: [...w.nodes, node] }))
      void refreshPorts(node)
      return id
    },

    duplicateNode: (id) => {
      const wf = get().workflow
      const src = wf?.nodes.find((n) => n.id === id)
      if (!wf || !src || src.type === 'goal' || src.type === 'operator' || locked()) return null
      const copy: WfNode = {
        ...withoutAgents(src),
        id: newId(src.type, new Set(wf.nodes.map((n) => n.id))),
        position: { x: src.position.x + 40, y: src.position.y + 40 },
      }
      edit((w) => ({ ...w, nodes: [...w.nodes, copy] }))
      void refreshPorts(copy)
      set({ selectedId: copy.id })
      return copy.id
    },

    removeNode: (id) => {
      const node = get().workflow?.nodes.find((n) => n.id === id)
      if (!node || node.type === 'goal' || node.type === 'operator' || locked()) return
      edit((w) => ({
        ...w,
        nodes: w.nodes.filter((n) => n.id !== id),
        edges: w.edges.filter((e) => e.source !== id && e.target !== id),
      }))
      cancelPortsRefresh(id)
      const rest = { ...get().portsByNode }
      delete rest[id]
      set({ portsByNode: rest, selectedId: get().selectedId === id ? null : get().selectedId })
    },

    moveNode: (id, position) => {
      if (locked()) return
      edit((w) => ({
        ...w,
        nodes: w.nodes.map((n) => (n.id === id ? { ...n, position: { x: position.x, y: position.y } } : n)),
      }))
    },

    updateConfig: (id, patch) => {
      if (!get().workflow?.nodes.some((n) => n.id === id) || locked()) return
      edit((w) => ({
        ...w,
        nodes: w.nodes.map((n) => (n.id === id ? { ...n, config: { ...n.config, ...patch } } : n)),
      }), `${id}:config:${Object.keys(patch).join()}`)
      schedulePortsRefresh(id)
    },

    retypeNode: (id, type, config) => {
      const wf = get().workflow
      const node = wf?.nodes.find((n) => n.id === id)
      const info = get().registry.find((t) => t.name === type)
      if (!wf || !node || !info || locked()) return
      const { kept, pruned } = dropVanishedEdges(wf.edges, id, { inputs: info.inputs, outputs: info.outputs })
      cancelPortsRefresh(id)
      portsSeq[id] = (portsSeq[id] ?? 0) + 1 // an in-flight refresh was for the old type
      const rest = { ...get().portsByNode }
      delete rest[id] // the new type's registry ports apply until a refresh says otherwise
      if (pruned.length) {
        localIssues = [...localIssues, ...pruned]
        set({ issues: [...get().issues, ...pruned] })
      }
      set({ portsByNode: rest })
      const keepsAgent = isBox({ ...node, type }, info) // only a box can have an agent
      edit((w) => ({
        ...w,
        nodes: w.nodes.map((n) => {
          if (n.id !== id) return n
          const { agent: _old, ...rest } = n
          return { ...(keepsAgent ? n : rest), type, config: config ?? n.config }
        }),
        edges: kept,
      }))
    },

    setTitle: (id, title) => patchNode(id, { title }),

    setNotes: (id, notes) => patchNode(id, { notes }),

    setAgent: (id, agent) => {
      if (locked()) return
      const node = get().workflow?.nodes.find((n) => n.id === id)
      if (!node || deepEqual(node.agent ?? null, agent)) return
      edit((w) => ({
        ...w,
        nodes: w.nodes.map((n) => {
          if (n.id !== id) return n
          const { agent: _old, ...rest } = n // removed: the saved node has no agent key
          return agent ? { ...rest, agent: { ...agent } } : rest
        }),
      }))
    },

    removeInnerAgent: (path) => {
      const wf = get().workflow
      const parts = path.split(BOX_SEP)
      if (!wf || parts.length < 2) return false
      const nodes = withoutAgentAt(wf.nodes, parts)
      if (!nodes) return false
      edit((w) => ({ ...w, nodes: withoutAgentAt(w.nodes, parts) ?? w.nodes }))
      // The open box shows its inside as read when opened: it shows the change at once.
      const key = boxKey(parts.slice(0, -1))
      const box = get().openBoxes[key]
      if (box) {
        const graph = { ...box.graph, nodes: box.graph.nodes.map((n) => (n.id === parts[parts.length - 1] ? withoutAgent(n) : n)) }
        set({ openBoxes: { ...get().openBoxes, [key]: { ...box, graph } } })
      }
      return true
    },

    canConnect: (req) => edgeFor(req) !== null,

    connect: (req) => {
      const edge = edgeFor(req)
      if (!edge) return false
      edit((w) => ({ ...w, edges: [...w.edges, edge] }))
      return true
    },

    removeEdge: (id) => {
      if (!get().workflow?.edges.some((e) => e.id === id) || locked()) return
      edit((w) => ({ ...w, edges: w.edges.filter((e) => e.id !== id) }))
    },

    toggleBack: (id) => {
      if (!get().workflow?.edges.some((e) => e.id === id && e.kind !== 'tool') || locked()) return
      edit((w) => ({ ...w, edges: w.edges.map((e) => (e.id === id ? { ...e, back: !e.back } : e)) }))
    },

    select: (id) => set({ selectedId: id }),

    save: () => {
      cancelPendingSave()
      saveChain = saveChain.then(putWorkflow)
      return saveChain
    },

    group: (ids) => editOnServer((slug) => api.groupNodes(slug, ids, GROUP_TITLE)),

    ungroup: (id) => editOnServer((slug) => api.ungroupNode(slug, id)),

    applyRemote: (m) => {
      const wf = get().workflow
      if (!wf || m.workflow.slug !== wf.slug || m.revision <= get().revision) return
      // The server echoes our own save to us too, possibly before the PUT replies. Anything else at
      // that revision would make our PUT fail with 409, whose merge then catches up.
      if (inFlight && m.by === 'owner' && m.revision === inFlight.revision + 1) {
        adoptSaved(m.workflow)
        return
      }
      // Our own group or ungroup, echoed before the route replies: adopt it without a toast.
      if (serverEdit === wf.slug && m.by === 'owner') {
        adoptRemote(get().dirty ? wf : m.workflow, m.workflow)
        return
      }
      const before = baseline ?? wf
      adoptRemote(get().dirty ? wf : m.workflow, m.workflow)
      useToasts.getState().push(`${m.by} ${describeChange(before, m.workflow, get().registry)}`)
      // The card notices follow the server's view of the code, and a placed library type that
      // this canvas has not seen yet (approved meanwhile) gets its form and secrets.
      void get().refreshWaiting()
      const known = new Set(get().registry.map((t) => t.name))
      if (m.workflow.nodes.some((n) => !known.has(n.type))) void get().loadRegistry().catch(() => {})
      void reloadBoxes()
    },

    openBox: async (id) => {
      const slug = get().workflow?.slug
      if (!slug) return
      const path = [...get().openPath, id]
      const key = boxKey(path)
      set({ openPath: path, selectedId: null })
      let box: BoxData
      try {
        box = await api.box(slug, key)
      } catch (err) {
        // Not a box, or gone: back to where it was opened from, if nothing moved on meanwhile.
        if (get().workflow?.slug === slug && boxKey(get().openPath) === key) {
          set({ openPath: path.slice(0, -1) })
          useToasts.getState().push(err instanceof Error ? err.message : String(err))
        }
        return
      }
      const now = boxKey(get().openPath)
      if (get().workflow?.slug !== slug || (now !== key && !now.startsWith(key + BOX_SEP))) return
      set({ openBoxes: { ...get().openBoxes, [key]: box } })
    },

    closeBox: (depth) => {
      const path = get().openPath.slice(0, Math.max(0, depth))
      const openBoxes: Record<string, BoxData> = {}
      for (let i = 1; i <= path.length; i++) {
        const k = boxKey(path.slice(0, i))
        const b = get().openBoxes[k]
        if (b) openBoxes[k] = b
      }
      set({ openPath: path, openBoxes, selectedId: null })
    },
  }
})
