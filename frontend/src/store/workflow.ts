import { create } from 'zustand'
import { ApiError, api } from '../api/client'
import type { NodeTypeInfo, PortInfo, ValidationIssue, WfEdge, WfNode, Workflow } from '../types'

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
  issues: ValidationIssue[]
  selectedId: string | null
  dirty: boolean
  saving: boolean
  portsByNode: Record<string, NodePorts>
  loadRegistry: () => Promise<void>
  open: (slug: string) => Promise<void>
  addNode: (type: string, position: Position) => string
  removeNode: (id: string) => void
  moveNode: (id: string, position: Position) => void
  updateConfig: (id: string, patch: Record<string, unknown>) => void
  setTitle: (id: string, title: string) => void
  setNotes: (id: string, notes: string) => void
  connect: (edge: EdgeRequest) => boolean
  removeEdge: (id: string) => void
  toggleBack: (id: string) => void
  select: (id: string | null) => void
  save: () => Promise<void>
}

const SAVE_DEBOUNCE_MS = 500
const PORTS_DEBOUNCE_MS = 300

export function isBackEdge(edge: WfEdge, workflow: Workflow): boolean {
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
  if (e.target === nodeId && !ports.inputs.some((p) => p.name === e.target_port)) return e.target_port
  if (e.source === nodeId && !ports.outputs.some((p) => p.name === e.source_port)) return e.source_port
  return null
}

// Client-side warnings (spec section 13: pruned edges) kept across saves until the next open.
let localIssues: ValidationIssue[] = []
let saveTimer: ReturnType<typeof setTimeout> | null = null
let saveChain: Promise<void> = Promise.resolve() // serializes PUTs so they land in order
let editSeq = 0 // bumps on every edit; lets save() know whether it saved the latest state
const portsSeq: Record<string, number> = {} // latest ports request per node
const portsTimers: Record<string, ReturnType<typeof setTimeout>> = {} // pending refresh per node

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

export const useWorkflow = create<WorkflowState>()((set, get) => {
  const portsOf = (id: string): NodePorts | undefined => {
    const known = get().portsByNode[id]
    if (known) return known
    const node = get().workflow?.nodes.find((n) => n.id === id)
    const info = node && get().registry.find((t) => t.name === node.type)
    return info ? { inputs: info.inputs, outputs: info.outputs } : undefined
  }

  const scheduleSave = () => {
    cancelPendingSave()
    saveTimer = setTimeout(() => {
      saveTimer = null
      void get().save()
    }, SAVE_DEBOUNCE_MS)
  }

  const edit = (fn: (wf: Workflow) => Workflow) => {
    const wf = get().workflow
    if (!wf) return
    editSeq++
    set({ workflow: fn(wf), dirty: true })
    scheduleSave()
  }

  const patchNode = (id: string, patch: Partial<Pick<WfNode, 'title' | 'notes'>>) => {
    const node = get().workflow?.nodes.find((n) => n.id === id)
    if (!node || Object.entries(patch).every(([k, v]) => node[k as keyof WfNode] === v)) return
    edit((w) => ({ ...w, nodes: w.nodes.map((n) => (n.id === id ? { ...n, ...patch } : n)) }))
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
    const pruned: ValidationIssue[] = []
    const kept = wf.edges.filter((e) => {
      const port = vanishedPort(e, node.id, ports)
      if (port === null) return true
      pruned.push({
        level: 'warning',
        message: `removed edge ${e.id}: port ${port} no longer exists`,
        node_id: null,
        edge_id: e.id,
      })
      return false
    })
    if (pruned.length) {
      localIssues = [...localIssues, ...pruned]
      set({ issues: [...get().issues, ...pruned] })
      edit((w) => ({ ...w, edges: kept }))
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

  const putWorkflow = async () => {
    const wf = get().workflow
    if (!wf) return
    const seq = editSeq
    set({ saving: true })
    try {
      const res = await api.saveWorkflow(wf)
      set({ issues: [...res.issues, ...localIssues], dirty: editSeq !== seq })
    } catch (err) {
      if (err instanceof ApiError && err.status === 400) {
        const detail = err.detail as { issues?: ValidationIssue[] } | null
        set({ issues: [...(detail?.issues ?? []), ...localIssues] })
      }
      set({ dirty: true })
    } finally {
      set({ saving: false })
    }
  }

  return {
    registry: [],
    workflow: null,
    issues: [],
    selectedId: null,
    dirty: false,
    saving: false,
    portsByNode: {},

    loadRegistry: async () => {
      set({ registry: await api.nodes() })
    },

    open: async (slug) => {
      cancelPendingSave()
      cancelPortsRefresh()
      localIssues = []
      const { workflow, issues } = await api.workflow(slug)
      set({ workflow, issues, selectedId: null, dirty: false, saving: false, portsByNode: {} })
      await Promise.all(workflow.nodes.map(refreshPorts))
    },

    addNode: (type, position) => {
      const wf = get().workflow
      if (!wf) throw new Error('no workflow open')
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

    removeNode: (id) => {
      const node = get().workflow?.nodes.find((n) => n.id === id)
      if (!node || node.type === 'goal') return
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
      edit((w) => ({
        ...w,
        nodes: w.nodes.map((n) => (n.id === id ? { ...n, position: { x: position.x, y: position.y } } : n)),
      }))
    },

    updateConfig: (id, patch) => {
      if (!get().workflow?.nodes.some((n) => n.id === id)) return
      edit((w) => ({
        ...w,
        nodes: w.nodes.map((n) => (n.id === id ? { ...n, config: { ...n.config, ...patch } } : n)),
      }))
      schedulePortsRefresh(id)
    },

    setTitle: (id, title) => patchNode(id, { title }),

    setNotes: (id, notes) => patchNode(id, { notes }),

    connect: (req) => {
      const wf = get().workflow
      if (!wf) return false
      const src = portsOf(req.source)?.outputs.find((p) => p.name === req.source_port)
      const tgt = portsOf(req.target)?.inputs.find((p) => p.name === req.target_port)
      if (!src || !tgt) return false
      if (src.type !== tgt.type && src.type !== 'any' && tgt.type !== 'any') return false
      const id = `${req.source}:${req.source_port}->${req.target}:${req.target_port}`
      if (wf.edges.some((e) => e.id === id)) return false
      const edge: WfEdge = { id, ...req, kind: 'data', back: false }
      // Like the backend (graph.validate), back-edges never count toward fan-in.
      const forwardTaken = wf.edges.some(
        (e) => e.target === req.target && e.target_port === req.target_port && !isBackEdge(e, wf),
      )
      if (forwardTaken && !tgt.many && !isBackEdge(edge, wf)) return false
      edit((w) => ({ ...w, edges: [...w.edges, edge] }))
      return true
    },

    removeEdge: (id) => {
      if (!get().workflow?.edges.some((e) => e.id === id)) return
      edit((w) => ({ ...w, edges: w.edges.filter((e) => e.id !== id) }))
    },

    toggleBack: (id) => {
      if (!get().workflow?.edges.some((e) => e.id === id)) return
      edit((w) => ({ ...w, edges: w.edges.map((e) => (e.id === id ? { ...e, back: !e.back } : e)) }))
    },

    select: (id) => set({ selectedId: id }),

    save: () => {
      cancelPendingSave()
      saveChain = saveChain.then(putWorkflow)
      return saveChain
    },
  }
})
