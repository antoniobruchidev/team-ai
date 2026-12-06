import { create } from 'zustand'
import { ApiError, api } from '../api/client'
import { connectRun, type RunConnection } from '../api/ws'
import type { BudgetPing, RunDetail, RunEvent, RunRecord, RunSummary, RunStatus, StartRunOptions, ValidationIssue } from '../types'
import { useWorkflow } from './workflow'

export type NodeRunStatus = 'idle' | 'running' | 'done' | 'failed' | 'waiting' | 'serving'

export interface NodeRunState {
  status: NodeRunStatus
  iteration: number
  preview?: string
  chunks: string
  error?: string
  durationMs?: number
  /** Event ts (seconds) of the current iteration's node_started. */
  startedAt?: number
  /** Cost and tokens (in + out) accrued by the current iteration, copied onto its timeline row. */
  cost?: number
  tokens?: number
  /** The `clip` input of the current iteration, as node_started carried it (a Display's waiting take). */
  clip?: unknown
  /** The `html` input of the current iteration, likewise (a waiting Display's page). */
  html?: unknown
  /** A serving node: its addresses by name, the connections made to its exposed ports (only those are
   *  counted: its own address goes straight to the app), the ports it exposes, and when it stops (ISO). */
  addresses?: Record<string, string>
  requests?: number
  exposed?: { port: number; reach: string }[]
  stopAt?: string | null
}

export interface TimelineRow {
  nodeId: string
  title: string
  iteration: number
  status: 'done' | 'failed' | 'running' | 'stopped' // the last two only on provisional rows built for display
  durationMs: number
  cost?: number
  tokens?: number
  note?: string
  /** A note about the run (who answered, a page, an acknowledgement), not a node execution:
   * left out of the cost tab and the inspector even when it carries a real node id. */
  kind?: 'note'
}

export interface LogLine {
  ts: number
  level: string
  nodeId: string | null
  message: string
}

/** One tool call an LLM node made: the tool node ran inside the LLM's step. */
export interface ToolCall {
  /** The calling LLM node and its iteration; the call renders under that step. */
  llmId: string
  iteration: number
  /** The tool's name as the model saw it, and the node that ran it. */
  tool: string
  toolNodeId: string
  arguments: unknown
  /** Set by tool_result: the outputs (blob references allowed) or the error. */
  done: boolean
  outputs?: Record<string, unknown>
  error?: string
  /** The tool node's own log lines and write approvals while the call was open. */
  notes: { ts: number; text: string }[]
}

export interface OpenWake {
  port: string
  iteration: number
  value: unknown
}

export interface PendingInput {
  nodeId: string
  iteration: number
  prompt: string
  schema: Record<string, unknown>
}

export interface PendingWrite {
  approvalId: number
  nodeId: string
  /** The inputs the node would write with; a value may be a blob reference. */
  inputs: Record<string, unknown>
  /** The node's saved config it would write with (where to: a recipient, a repo). */
  config: Record<string, unknown>
  /** What matters most about what will run (an app's program, its exposed ports, its network). */
  summary?: string
  /** The price the node quoted for this write; absent when it quotes none. */
  quote?: { cost_usd: number; lines: string[] }
}

/** The part of the run state derived from events; what `applyEvent` reduces over. */
export interface RunData {
  run: RunRecord | null
  status: RunStatus | null
  nodes: Record<string, NodeRunState>
  timeline: TimelineRow[]
  log: LogLine[]
  toolCalls: ToolCall[]
  outputs: Record<string, Record<number, Record<string, unknown>>>
  cost: number
  tokensIn: number
  tokensOut: number
  /** Inputs waiting for the owner, oldest first: parallel branches (several Displays) can wait at once. */
  pendingInputs: PendingInput[]
  /** Writes waiting for the owner, oldest first: parallel branches can wait at once. */
  pendingWrites: PendingWrite[]
  /** Operator wakes delivered and not yet answered by an emit or done. */
  openWakes: OpenWake[]
  /** Paid services each node reported use of, summed over its iterations: quantity in the service's unit. */
  services: Record<string, Record<string, ServiceUse>>
  /** Each node's warnings (a refused or unpriced spend), once each, in arrival order. */
  warnings: Record<string, string[]>
  /** The budget question the attached run is waiting on, else null. */
  budgetPing: BudgetPing | null
  /** The run's first node failure, as `<node title>: <error>`. */
  failure: string | null
  /** Why the run ended, once it has: the first failure of a failed run, the reason a run was stopped. */
  endReason: string | null
}

export interface ServiceUse {
  quantity: number
  cost: number
}

export type RunConnectionState = 'live' | 'stale' | 'closed'

export interface RunState extends RunData {
  runs: RunSummary[]
  /** `stale`: the event stream was lost mid-run; the view shows the last known state. */
  connection: RunConnectionState
  error: string | null
  start: (slug: string, opts?: StartRunOptions) => Promise<void>
  stop: () => Promise<void>
  step: () => Promise<void>
  provideInput: (nodeId: string, value: unknown) => Promise<void>
  /** Owner's decision on the pending write; rejects when the server refuses. */
  decideWrite: (approvalId: number, approve: boolean, reason: string) => Promise<void>
  /** Resolves true on success; on failure the message goes to `error` and it resolves false. */
  emit: (port: string, value: unknown) => Promise<boolean>
  done: () => Promise<boolean>
  /** Applies the current graph to the live run; failures go to `error`. */
  apply: () => Promise<void>
  attach: (runId: string, titleFor?: (nodeId: string) => string) => Promise<void>
  /** Refetches the selected run when it has no stream (it finished): events stored after its
   * end, such as an acknowledgement, show up. A live run gets them from its stream. */
  reload: () => Promise<void>
  detach: () => void
  /** The ping bar is gone: answered, or no longer open. */
  clearBudgetPing: () => void
  loadRuns: (slug: string) => Promise<void>
  /** Reloads the run list and attaches to the newest run when it is live and the attached run
   * is not (a run the operator started through the harness never goes through `start`). */
  follow: (slug: string) => Promise<void>
}

export const LIVE_STATUSES: readonly RunStatus[] = ['running', 'waiting', 'paused', 'serving']
export const isLive = (s: RunStatus | null | undefined): boolean => !!s && LIVE_STATUSES.includes(s)

const PREVIEW_CHARS = 160
const LOG_CAP = 2000
const CALL_CAP = 2000 // tool calls kept per run, and notes kept per call

export function initialRunData(): RunData {
  return {
    run: null,
    status: null,
    nodes: {},
    timeline: [],
    log: [],
    toolCalls: [],
    outputs: {},
    cost: 0,
    tokensIn: 0,
    tokensOut: 0,
    pendingInputs: [],
    pendingWrites: [],
    openWakes: [],
    services: {},
    warnings: {},
    budgetPing: null,
    failure: null,
    endReason: null,
  }
}

const tail = (s: string) => (s.length > PREVIEW_CHARS ? s.slice(-PREVIEW_CHARS) : s)

/** Short display string for a node's first output (a blob ref shows its preview). */
export function previewOf(outputs: Record<string, unknown> | undefined): string | undefined {
  const first = outputs ? Object.values(outputs)[0] : undefined
  if (first === undefined) return undefined
  if (first && typeof first === 'object' && '$blob' in first) {
    return String((first as { preview?: unknown }).preview ?? '')
  }
  const text = typeof first === 'string' ? first : JSON.stringify(first)
  return text.length > PREVIEW_CHARS ? `${text.slice(0, PREVIEW_CHARS)}…` : text
}

const BOX_ORDER: NodeRunStatus[] = ['failed', 'running', 'serving', 'waiting', 'done'] // the first one found wins

/** A box's run state: the combined state of the nodes run under it (ids `<box>.<inner>`, nested
 * `<box>.<a>.<b>`). An error wins, then running, then waiting, then done; otherwise idle. */
export function boxRunStatus(nodes: Record<string, NodeRunState>, boxId: string): NodeRunStatus {
  const prefix = `${boxId}.`
  const seen = new Set<NodeRunStatus>()
  for (const [id, n] of Object.entries(nodes)) if (id.startsWith(prefix)) seen.add(n.status)
  return BOX_ORDER.find((s) => seen.has(s)) ?? 'idle'
}

/** Ends a run in the view: adopts `status` and idles (or fails) nodes still running or waiting. */
export function settle<S extends RunData>(state: S, status: RunStatus): S {
  const leftover: NodeRunStatus = status === 'failed' ? 'failed' : 'idle'
  const nodes: Record<string, NodeRunState> = {}
  for (const [nid, n] of Object.entries(state.nodes)) {
    nodes[nid] = n.status === 'running' || n.status === 'waiting' || n.status === 'serving' ? { ...n, status: leftover } : n
  }
  return { ...state, status, nodes, pendingInputs: [], pendingWrites: [], openWakes: [] }
}

const num = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) ? v : 0)

/** Row key for note-only rows; no real node id can contain a colon-prefixed namespace like this, so
 * they never merge with a node's rows in the cost tab or the inspector. */
const NOTICE_ID = 'harness:notice'
const noteRow = (nodeId: string, title: string, iteration: number | null, note: string): TimelineRow => ({
  nodeId,
  title,
  iteration: iteration ?? 0,
  status: 'done',
  durationMs: 0,
  note,
  kind: 'note',
})

/** Per-node runs, tokens and cost for the cost tab; note rows are not executions. */
export function costByNode(timeline: TimelineRow[]): [string, { title: string; runs: number; cost: number; tokens: number }][] {
  const acc = new Map<string, { title: string; runs: number; cost: number; tokens: number }>()
  for (const r of timeline) {
    if (r.kind === 'note') continue
    const row = acc.get(r.nodeId) ?? { title: r.title, runs: 0, cost: 0, tokens: 0 }
    row.runs += 1
    row.cost += r.cost ?? 0
    row.tokens += r.tokens ?? 0
    acc.set(r.nodeId, row)
  }
  return [...acc.entries()]
}

/** The node's latest execution row, for the inspector's footer. */
export const lastNodeRow = (timeline: TimelineRow[], nodeId: string): TimelineRow | undefined =>
  timeline.findLast((r) => r.nodeId === nodeId && r.kind !== 'note')

/** A tool node's log and write-approval events land on that node, not on the LLM that called it;
 * while a call to it is open they are also kept with the call so the timeline can show them there. */
function noteOnOpenCall<S extends RunData>(state: S, e: RunEvent): S {
  if (!e.node_id) return state
  const at = state.toolCalls.findLastIndex((c) => !c.done && c.toolNodeId === e.node_id)
  if (at < 0) return state
  const p = e.payload ?? {}
  const text =
    e.type === 'log'
      ? `${String(p.level ?? 'info')}: ${String(p.message ?? '')}`
      : e.type === 'write_approval_requested'
        ? 'write approval requested'
        : `write ${p.approved === true ? 'approved' : 'rejected'}`
  const toolCalls = [...state.toolCalls]
  toolCalls[at] = { ...toolCalls[at], notes: [...toolCalls[at].notes.slice(-(CALL_CAP - 1)), { ts: e.ts, text }] }
  return { ...state, toolCalls }
}

/** Pure reducer: folds one run event into the run state. */
export function applyEvent<S extends RunData>(state: S, e: RunEvent, titleFor: (nodeId: string) => string): S {
  if (e.type === 'log' || e.type === 'write_approval_requested' || e.type === 'write_approval_decided') {
    state = noteOnOpenCall(state, e)
  }
  const id = e.node_id
  const p = e.payload ?? {}
  const node = id ? state.nodes[id] : undefined
  const putNode = (patch: Partial<NodeRunState>): S => {
    if (!id) return state
    const base: NodeRunState = node ?? { status: 'idle', iteration: e.iteration ?? 1, chunks: '' }
    return { ...state, nodes: { ...state.nodes, [id]: { ...base, ...patch } } }
  }

  switch (e.type) {
    case 'run_started':
      return { ...state, status: 'running' }

    case 'node_started':
      return putNode({
        status: 'running',
        iteration: e.iteration ?? 1,
        chunks: '',
        preview: undefined,
        error: undefined,
        durationMs: undefined,
        startedAt: e.ts,
        cost: undefined,
        tokens: undefined,
        clip: (p.inputs as Record<string, unknown> | undefined)?.clip,
        html: (p.inputs as Record<string, unknown> | undefined)?.html,
      })

    case 'node_chunk': {
      const prev = p.reset === true ? '' : (node?.chunks ?? '')
      const chunks = prev + (typeof p.text === 'string' ? p.text : '')
      return putNode({ chunks, preview: chunks ? tail(chunks) : undefined })
    }

    case 'node_finished':
    case 'node_failed': {
      if (!id) return state
      const iteration = e.iteration ?? node?.iteration ?? 1
      const durationMs = node?.startedAt !== undefined ? Math.round((e.ts - node.startedAt) * 1000) : 0
      const failed = e.type === 'node_failed'
      const error = failed ? String(p.error ?? 'failed') : undefined
      const outputs = failed ? undefined : ((p.outputs ?? {}) as Record<string, unknown>)
      const row: TimelineRow = {
        nodeId: id,
        title: titleFor(id),
        iteration,
        status: failed ? 'failed' : 'done',
        durationMs,
        ...(node?.cost !== undefined && { cost: node.cost }),
        ...(node?.tokens !== undefined && { tokens: node.tokens }),
        ...(error !== undefined && { note: error }),
      }
      const next = putNode({
        status: failed ? 'failed' : node?.status === 'serving' ? 'serving' : 'done', // a service goes on after its node returned
        iteration,
        durationMs,
        error,
        preview: failed ? node?.preview : (previewOf(outputs) ?? node?.preview),
      })
      return {
        ...next,
        timeline: [...state.timeline, row],
        outputs: outputs ? { ...state.outputs, [id]: { ...state.outputs[id], [iteration]: outputs } } : state.outputs,
        failure: state.failure ?? (failed ? `${titleFor(id)}: ${error}` : null),
      }
    }

    case 'service_started': {
      const raw = p.addresses
      const addresses: Record<string, string> = {}
      if (raw && typeof raw === 'object') for (const [k, v] of Object.entries(raw)) addresses[k] = String(v)
      const exposed = Array.isArray(p.exposed)
        ? p.exposed.filter((e): e is { port: number; reach: string } =>
          !!e && typeof e === 'object' && typeof (e as { port?: unknown }).port === 'number')
          .map((e) => ({ port: e.port, reach: String(e.reach) }))
        : []
      return putNode({ status: 'serving', addresses, requests: 0, exposed, stopAt: null })
    }

    case 'service_event':
      return state  // an event is not a request: `requests` counts proxy connections, from the server only

    case 'service_stopped':
      return putNode({ status: 'done' })

    case 'node_waiting_input': {
      if (!id) return state
      const next = putNode({ status: 'waiting' })
      return {
        ...next,
        status: state.status === 'running' ? 'waiting' : state.status,
        pendingInputs: [
          ...state.pendingInputs.filter((w) => w.nodeId !== id),
          {
            nodeId: id,
            iteration: e.iteration ?? 1,
            prompt: typeof p.prompt === 'string' ? p.prompt : '',
            schema: (p.schema ?? { type: 'string' }) as Record<string, unknown>,
          },
        ],
      }
    }

    case 'agent_step_waiting':
      // The step waits for the Operator's subagent, not for the owner: no pending input, and the
      // run itself keeps its status.
      return id ? putNode({ status: 'waiting' }) : state

    case 'agent_step_answered':
      return id ? putNode({ status: 'running' }) : state

    case 'write_approval_requested': {
      if (!id || typeof p.approval_id !== 'number') return state
      const inputs = p.inputs && typeof p.inputs === 'object' ? (p.inputs as Record<string, unknown>) : {}
      const config = p.config && typeof p.config === 'object' ? (p.config as Record<string, unknown>) : {}
      const rest = state.pendingWrites.filter((w) => w.approvalId !== p.approval_id)
      const q = p.quote as { cost_usd?: unknown; lines?: unknown } | null | undefined
      const quote =
        q && typeof q === 'object' && typeof q.cost_usd === 'number'
          ? { cost_usd: q.cost_usd, lines: Array.isArray(q.lines) ? q.lines.filter((l): l is string => typeof l === 'string') : [] }
          : undefined
      return {
        ...state,
        pendingWrites: [...rest, {
          approvalId: p.approval_id, nodeId: id, inputs, config, ...(quote && { quote }),
          ...(typeof p.summary === 'string' && p.summary && { summary: p.summary }),
        }],
      }
    }

    case 'write_approval_decided':
      return state.pendingWrites.some((w) => w.approvalId === p.approval_id)
        ? { ...state, pendingWrites: state.pendingWrites.filter((w) => w.approvalId !== p.approval_id) }
        : state

    case 'node_input_received': {
      const next = putNode({ status: 'running' })
      const answered =
        p.by === 'operator'
          ? ' · answered by operator'
          : p.by === 'telegram'
            ? ' · answered by owner via Telegram'
            : ''
      const rows = answered
        ? [...state.timeline, noteRow(id ?? NOTICE_ID, id ? titleFor(id) : 'Operator', e.iteration, `input received${answered}`)]
        : state.timeline
      return {
        ...next,
        timeline: rows,
        status: state.status === 'waiting' ? 'running' : state.status,
        pendingInputs: state.pendingInputs.filter((w) => w.nodeId !== id),
      }
    }

    case 'usage': {
      const cost = num(p.cost)
      const tokens = num(p.tokens_in) + num(p.tokens_out)
      const next = {
        ...state,
        cost: state.cost + cost,
        tokensIn: state.tokensIn + num(p.tokens_in),
        tokensOut: state.tokensOut + num(p.tokens_out),
      }
      if (!id) return next
      if (typeof p.service === 'string') {
        const mine = next.services[id] ?? {}
        const use = mine[p.service] ?? { quantity: 0, cost: 0 }
        const sum = { quantity: use.quantity + num(p.quantity), cost: use.cost + cost }
        next.services = { ...next.services, [id]: { ...mine, [p.service]: sum } }
      }
      const rowIdx = state.timeline.findLastIndex((r) => r.nodeId === id && r.iteration === e.iteration && r.kind !== 'note')
      if (rowIdx >= 0) {
        const timeline = [...state.timeline]
        const row = timeline[rowIdx]
        timeline[rowIdx] = { ...row, cost: (row.cost ?? 0) + cost, tokens: (row.tokens ?? 0) + tokens }
        return { ...next, timeline }
      }
      if (node && node.iteration === e.iteration) {
        const acc = { ...node, cost: (node.cost ?? 0) + cost, tokens: (node.tokens ?? 0) + tokens }
        return { ...next, nodes: { ...state.nodes, [id]: acc } }
      }
      return next
    }

    case 'log': {
      const line: LogLine = { ts: e.ts, level: String(p.level ?? 'info'), nodeId: id, message: String(p.message ?? '') }
      const log = state.log.length >= LOG_CAP ? [...state.log.slice(-(LOG_CAP - 1)), line] : [...state.log, line]
      // Only ctx.warn logs at `warn`: kept apart from the capped log so the cost tab never loses one.
      const seen = id ? (state.warnings[id] ?? []) : []
      if (id && line.level === 'warn' && !seen.includes(line.message)) {
        return { ...state, log, warnings: { ...state.warnings, [id]: [...seen, line.message] } }
      }
      return { ...state, log }
    }

    case 'tool_called': {
      if (!id) return state
      const call: ToolCall = {
        llmId: id,
        iteration: e.iteration ?? 1,
        tool: String(p.tool ?? ''),
        toolNodeId: String(p.node_id ?? ''),
        arguments: p.arguments,
        done: false,
        notes: [],
      }
      const toolCalls = state.toolCalls.length >= CALL_CAP ? state.toolCalls.slice(-(CALL_CAP - 1)) : state.toolCalls
      return { ...state, toolCalls: [...toolCalls, call] }
    }

    case 'tool_result': {
      const at = state.toolCalls.findIndex((c) => !c.done && c.llmId === id && c.toolNodeId === String(p.node_id ?? ''))
      if (at < 0) return state
      const toolCalls = [...state.toolCalls]
      const error = typeof p.error === 'string' ? p.error : undefined
      toolCalls[at] = {
        ...toolCalls[at],
        done: true,
        ...(error !== undefined ? { error } : { outputs: (p.outputs ?? {}) as Record<string, unknown> }),
      }
      return { ...state, toolCalls }
    }

    case 'operator_woken':
    case 'operator_emitted':
    case 'operator_done':
    case 'workflow_applied': {
      const woken = e.type === 'operator_woken'
      const applied = e.type === 'workflow_applied'
      const port = String(p.port ?? '')
      const note = woken
        ? `woke on ${port}`
        : applied
          ? `graph applied (rev ${String(p.revision ?? '?')})`
          : e.type === 'operator_emitted'
            ? `emitted ${port}`
            : 'done'
      const row: TimelineRow = {
        nodeId: id ?? 'operator',
        title: id ? titleFor(id) : 'Operator',
        iteration: e.iteration ?? 0,
        status: 'done',
        durationMs: 0,
        note,
      }
      if (applied) {
        const revision = p.revision
        const run =
          state.run && typeof revision === 'number'
            ? { ...state.run, workflow_snapshot: { ...state.run.workflow_snapshot, revision } }
            : state.run
        return { ...state, run, timeline: [...state.timeline, row] }
      }
      // An answer closes the wakes up to its iteration; one that arrived meanwhile stays open
      // (the backend keeps it too).
      const answered = e.iteration ?? Number.POSITIVE_INFINITY
      const openWakes = woken
        ? [...state.openWakes, { port, iteration: e.iteration ?? 0, value: p.value }]
        : state.openWakes.filter((w) => w.iteration !== answered)
      const next = putNode({ status: openWakes.length > 0 ? 'waiting' : 'idle' })
      return { ...next, timeline: [...state.timeline, row], openWakes }
    }

    case 'guard_tripped':
    case 'notified':
    case 'acknowledged': {
      const note =
        e.type === 'guard_tripped'
          ? `Guard tripped: ${String(p.message ?? '')}`
          : e.type === 'notified'
            ? p.escalate === true
              ? 'Owner paged'
              : 'Owner notified'
            : p.via === 'super'
              ? 'Closed by the reviewer'
              : `Owner acknowledged via ${String(p.via ?? '?')}`
      return { ...state, timeline: [...state.timeline, noteRow(NOTICE_ID, 'Operator', e.iteration, note)] }
    }

    case 'run_finished': {
      const status = (typeof p.status === 'string' ? p.status : 'completed') as RunStatus
      const reason = typeof p.reason === 'string' && p.reason ? p.reason : null
      const endReason = status === 'failed' ? (state.failure ?? null) : status === 'stopped' ? reason : null
      const settled = { ...settle(state, status), endReason }
      if (!reason) return settled
      return { ...settled, timeline: [...settled.timeline, noteRow(NOTICE_ID, 'Run', e.iteration, `${status} · ${p.reason}`)] }
    }

    default:
      return state
  }
}

/** A node's title from the open workflow, else from the run's snapshot, else its id. */
export function nodeTitle(nodeId: string, run: RunRecord | null): string {
  const t = workflowTitle(nodeId)
  if (t !== nodeId) return t
  const n = run?.workflow_snapshot?.nodes?.find((x) => x.id === nodeId)
  return n?.title || n?.type || nodeId
}

function workflowTitle(nodeId: string): string {
  const { workflow, registry } = useWorkflow.getState()
  const node = workflow?.nodes.find((n) => n.id === nodeId)
  if (!node) return nodeId
  return node.title || registry.find((t) => t.name === node.type)?.title || node.type
}

let conn: RunConnection | null = null
let attachToken = 0 // bumps per attach; stale async results compare against it
let stepping = false // the attached run is in step mode (pauses between launches)
let startInStepMode = false // set by start({step}) for the attach that follows
let statusTimer: ReturnType<typeof setTimeout> | null = null
const PING_REFRESH_MS = 30_000
let pingTimer: ReturnType<typeof setTimeout> | null = null
let pingInFlight = false
let pingAgain = false

function clearPingTimer() {
  if (pingTimer !== null) clearTimeout(pingTimer)
  pingTimer = null
}

function clearStatusTimer() {
  if (statusTimer !== null) clearTimeout(statusTimer)
  statusTimer = null
}

/** A readable message for a failed call: the error-level issues of a refused graph, or an
 * `{error, hint}` body, instead of a bare "HTTP 400". */
export function describeError(e: unknown): string {
  if (e instanceof ApiError && e.detail && typeof e.detail === 'object') {
    const d = e.detail as { issues?: ValidationIssue[]; error?: unknown; hint?: unknown }
    if (Array.isArray(d.issues)) {
      const errors = d.issues.filter((i) => i.level === 'error').map((i) => i.message)
      if (errors.length > 0) return errors.join('; ')
    }
    if (typeof d.error === 'string') return typeof d.hint === 'string' ? `${d.error}: ${d.hint}` : d.error
  }
  return e instanceof Error ? e.message : String(e)
}

/** Lays the server's serving facts (request count, stop time) over the nodes that serve. */
function withServing(nodes: Record<string, NodeRunState>, services: RunDetail['services']): Record<string, NodeRunState> {
  if (!services?.length) return nodes
  const next = { ...nodes }
  for (const sv of services) {
    const n = next[sv.node_id]
    if (n && n.status === 'serving') next[sv.node_id] = { ...n, requests: sv.requests, exposed: sv.exposed, stopAt: sv.stop_at }
  }
  return next
}

const SERVING_REFRESH_MS = 5000
let servingTimer: ReturnType<typeof setTimeout> | null = null
function clearServingTimer() {
  if (servingTimer !== null) clearTimeout(servingTimer)
  servingTimer = null
}

export const useRun = create<RunState>()((set, get) => {
  /**
   * Refetches the run record. Its status is adopted while the view is live; a terminal status
   * only with `adoptTerminal` (the stream is gone, so no run_finished will arrive).
   */
  const refresh = async (token: number, adoptTerminal = false) => {
    const id = get().run?.id
    if (!id) return
    try {
      const { run, services } = await api.run(id)
      if (token !== attachToken) return
      set((s) => {
        if (!isLive(s.status)) return { run }
        if (isLive(run.status)) return { run, status: run.status, nodes: withServing(s.nodes, services) }
        return adoptTerminal ? { ...settle(s, run.status), run } : { run }
      })
    } catch {
      // transient: the next event or refresh will catch up
    }
  }

  /** Re-reads the run's open budget ping: one request at a time (a call that arrives meanwhile
   * runs once more afterwards), and while a ping is set it repeats every PING_REFRESH_MS, which
   * also clears a ping answered elsewhere or withdrawn, neither of which emits an event. */
  const refreshPing = async (token: number) => {
    const id = get().run?.id
    if (!id) return
    if (pingInFlight) {
      pingAgain = true
      return
    }
    pingInFlight = true
    try {
      const { budget_ping } = await api.run(id)
      if (token !== attachToken) return
      set({ budgetPing: budget_ping ?? null })
    } catch {
      // transient: the timer or the next notification will catch up
    } finally {
      pingInFlight = false
      if (token === attachToken) {
        if (pingAgain) {
          pingAgain = false
          void refreshPing(token)
        } else watchPing(token)
      }
    }
  }

  const watchPing = (token: number) => {
    clearPingTimer()
    if (!get().budgetPing) return
    pingTimer = setTimeout(() => {
      pingTimer = null
      void refreshPing(token)
    }, PING_REFRESH_MS)
  }

  // In step mode the scheduler pauses between launches without emitting an event.
  const refreshSoon = (token: number) => {
    clearStatusTimer()
    statusTimer = setTimeout(() => {
      statusTimer = null
      void refresh(token)
    }, 300)
  }

  /** While any node serves, re-reads the run every SERVING_REFRESH_MS for its request counts and stop times. */
  const watchServing = (token: number) => {
    if (token !== attachToken) return // a stale chain never touches the current run's timer
    clearServingTimer()
    if (!Object.values(get().nodes).some((n) => n.status === 'serving')) return
    servingTimer = setTimeout(() => {
      servingTimer = null
      void refresh(token).finally(() => watchServing(token))
    }, SERVING_REFRESH_MS)
  }

  /** Runs an api call; a failure lands in `error` instead of rejecting. */
  const attempt = async (call: () => Promise<unknown>): Promise<boolean> => {
    try {
      await call()
      set({ error: null })
      return true
    } catch (e) {
      set({ error: describeError(e) })
      return false
    }
  }

  return {
    ...initialRunData(),
    runs: [],
    connection: 'closed',
    error: null,

    start: async (slug, opts = {}) => {
      const run = await api.startRun(slug, opts)
      startInStepMode = !!opts.step
      set((s) => ({ runs: [run, ...s.runs.filter((r) => r.id !== run.id)] }))
      await get().attach(run.id)
    },

    stop: async () => {
      const id = get().run?.id
      if (id) await api.stopRun(id)
    },

    step: async () => {
      const id = get().run?.id
      if (!id) return
      stepping = true
      await api.stepRun(id)
      set((s) => ({ status: s.status === 'paused' ? 'running' : s.status }))
      refreshSoon(attachToken)
    },

    provideInput: async (nodeId, value) => {
      const { run, pendingInputs } = get()
      const pending = pendingInputs.find((w) => w.nodeId === nodeId)
      if (!run || !pending) return
      await api.provideInput(run.id, nodeId, value)
      // Identity, not nodeId: a looping node may already be asking again (a newer request).
      set((s) => (s.pendingInputs.includes(pending) ? { pendingInputs: s.pendingInputs.filter((w) => w !== pending) } : {}))
    },

    decideWrite: async (approvalId, approve, reason) => {
      const run = get().run
      if (!run) return
      await api.decideWrite(run.id, approvalId, approve, reason)
      set((s) => ({ pendingWrites: s.pendingWrites.filter((w) => w.approvalId !== approvalId) }))
    },

    emit: async (port, value) => {
      const id = get().run?.id
      if (!id) return false
      return attempt(() => api.emit(id, port, value, get().openWakes[0]?.iteration))
    },

    done: async () => {
      const id = get().run?.id
      if (!id) return false
      return attempt(() => api.done(id, get().openWakes[0]?.iteration))
    },

    apply: async () => {
      const id = get().run?.id
      if (id) await attempt(() => api.applyToRun(id))
    },

    attach: async (runId, titleFor) => {
      get().detach()
      const token = attachToken
      const { run, events, budget_ping } = await api.run(runId)
      if (token !== attachToken) return
      stepping = startInStepMode || run.status === 'paused'
      startInStepMode = false
      const title = titleFor ?? ((nodeId: string) => nodeTitle(nodeId, run))
      let data: RunData = { ...initialRunData(), run, status: run.status }
      for (const e of events) data = applyEvent(data, e, title)
      // The record's status is authoritative (it overlays paused/waiting); totals come from events.
      // A terminal record without a run_finished event (e.g. interrupted) still settles its nodes.
      data = isLive(run.status) ? { ...data, status: run.status } : settle(data, run.status)
      set({ ...data, budgetPing: budget_ping ?? null, connection: isLive(run.status) ? 'live' : 'closed', error: null })
      watchPing(token)
      if (!isLive(run.status)) return
      if (Object.values(get().nodes).some((n) => n.status === 'serving')) void refresh(token)
      watchServing(token)
      if (stepping) refreshSoon(token)
      const lastSeq = events.length ? events[events.length - 1].seq : -1
      conn = connectRun(
        runId,
        lastSeq,
        (e) => {
          if (token !== attachToken) return
          set((s) => applyEvent(s, e, title))
          if (e.type === 'service_started') {
            void refresh(token)
            if (servingTimer === null) watchServing(token)
          }
          if (e.type === 'run_finished') {
            set({ budgetPing: null })
            clearPingTimer()
            clearStatusTimer()
            clearServingTimer()
            void refresh(token)
          } else if (e.type === 'notified') {
            void refreshPing(token)
          } else if (stepping && (e.type === 'node_finished' || e.type === 'node_failed')) {
            refreshSoon(token)
          }
        },
        (reason) => {
          if (token !== attachToken) return
          conn = null
          if (reason === 'eof') {
            set({ connection: 'closed' })
            return
          }
          clearStatusTimer()
          set({ connection: 'stale', error: 'Lost connection to the run; showing last known state' })
          void refresh(token, true)
        },
      )
    },

    reload: async () => {
      const { run, status } = get()
      if (run && !isLive(status)) await get().attach(run.id)
    },

    detach: () => {
      attachToken += 1
      pingAgain = false
      clearPingTimer()
      clearStatusTimer()
      clearServingTimer()
      conn?.close()
      conn = null
    },

    clearBudgetPing: () => set({ budgetPing: null }),

    loadRuns: async (slug) => {
      const runs = await api.runs(slug)
      set({ runs })
    },

    follow: async (slug) => {
      await get().loadRuns(slug)
      const { runs, run, status } = get()
      const newest = runs[0]
      if (!newest || !isLive(newest.status) || newest.id === run?.id) return
      if (run && isLive(status)) return // never yank the owner off a live run
      await get().attach(newest.id)
    },
  }
})
