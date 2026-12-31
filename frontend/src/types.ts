// Mirrors backend shapes (snake_case as sent by the API).

export interface PortInfo {
  name: string
  type: string
  required: boolean
  many: boolean
}

export interface NodeTypeInfo {
  name: string
  family: string
  title: string
  description: string
  inputs: PortInfo[]
  outputs: PortInfo[]
  config_schema: Record<string, unknown>
  ui: Record<string, unknown>
  /** The card offers a `tools` handle: tool edges may end here (llm_call). */
  accepts_tools?: boolean
  /** Running this node spends real money (video_render). */
  spends_money?: boolean
  /** Paid services the node reports use of (a library node's come from its spec). */
  services?: string[]
  /** Secrets a built-in declares (a library node declares its own under `library`). */
  secrets?: string[]
  /** Set on a library node type (`lib:<name>@<v>`); null on every other. */
  library?: { name: string; version: number; family?: string | null; variant?: string | null; registry_name?: string; effect: 'read' | 'write'; secrets: string[]; packages: string[]; network?: boolean; lan?: boolean; host_ports?: number[]; master?: boolean; inside?: number } | null
}

export interface WfNode {
  id: string
  type: string
  title: string
  position: { x: number; y: number }
  config: Record<string, unknown>
  notes?: string
  /** The agent that looks after a box (groups and master nodes only); absent for none. */
  agent?: BoxAgent
}

/** A box's agent: the permission profile it acts under and the owner's instructions (≤ 4000 chars). */
export interface BoxAgent {
  profile: string
  instructions: string
}

/** A permission profile: the actions a box agent under it may take; every one may read. */
export interface AgentProfile {
  name: string
  actions: string[]
  /** Claude Code tool groups: 'web', 'files'. */
  tools: string[]
}

/** One post to a webhook as the log keeps it; `count` is how many times a refusal of this kind repeated. */
export interface WebhookPost {
  /** Unix seconds. */
  at: number
  status: number
  outcome: string
  run_id: string | null
  count: number
}

/** A row of GET /api/webhooks; newest post first. */
export interface Webhook {
  name: string
  slug: string
  enabled: boolean
  /** Unix seconds. */
  created_at: number
  posts: WebhookPost[]
}

/** A box's inside: a `group` node's config, or the graph a master node's version pins. */
export interface InnerGraph {
  nodes: WfNode[]
  edges: WfEdge[]
  inputs: { name: string; type: string; targets: [string, string][] }[]
  outputs: { name: string; type: string; node: string; port: string }[]
}

export interface WfEdge {
  id: string
  source: string
  source_port: string
  target: string
  target_port: string
  kind: 'data' | 'tool'
  back: boolean
}

export interface RunSettings {
  concurrency: number
  max_iterations_per_node: number
}

/** A row of GET /api/workflows: `operator` while its session is alive, `run` its live run's status. */
export interface WorkflowListItem {
  slug: string
  name: string
  updated_at: string
  operator: boolean
  run: 'running' | 'waiting' | 'paused' | null
  /** Which file opens: the user's own, or the shipped example. */
  source: 'user' | 'example'
  /** A shipped example has this slug: deleting the user's copy brings it back. */
  has_example: boolean
}

export interface Workflow {
  version: number
  name: string
  slug: string
  nodes: WfNode[]
  edges: WfEdge[]
  settings: RunSettings
  revision: number
}

export interface ValidationIssue {
  level: 'error' | 'warning'
  message: string
  node_id: string | null
  edge_id: string | null
}

export type RunStatus =
  | 'running'
  | 'waiting'
  | 'paused'
  | 'serving'
  | 'completed'
  | 'failed'
  | 'stopped'
  | 'interrupted'

export interface RunRecord {
  id: string
  workflow_slug: string
  parent_run_id: string | null
  status: RunStatus
  started_at: number
  finished_at: number | null
  goal_result: unknown
  cost: number
  tokens_in: number
  tokens_out: number
  workflow_snapshot: Workflow
  /** Why a stopped run was stopped ("stopped by you", "ceiling of $20.00 reached"). */
  stop_reason?: string | null
  /** The list only: RunPod has not billed this run yet, so its cost is an estimate. */
  cost_pending?: boolean
  /** "test" for the run of a node test. */
  kind?: 'run' | 'test'
}

/** A run as the list returns it: no workflow snapshot (GET the run for that). */
export type RunSummary = Omit<RunRecord, 'workflow_snapshot'>

export type EventType =
  | 'run_started'
  | 'run_finished'
  | 'node_started'
  | 'node_chunk'
  | 'node_finished'
  | 'node_failed'
  | 'node_waiting_input'
  | 'node_input_received'
  | 'agent_step_waiting'
  | 'agent_step_answered'
  | 'write_approval_requested'
  | 'write_approval_decided'
  | 'log'
  | 'tool_called'
  | 'tool_result'
  | 'usage'
  | 'operator_woken'
  | 'operator_emitted'
  | 'operator_done'
  | 'workflow_applied'
  | 'guard_tripped'
  | 'notified'
  | 'acknowledged'
  | 'service_started'
  | 'service_event'
  | 'service_stopped'
  | 'box_agent_done'

export interface RunEvent {
  seq: number
  run_id: string
  ts: number
  type: EventType
  node_id: string | null
  iteration: number | null
  payload: Record<string, unknown>
}

export interface ProviderInfo {
  name: string
  kind: 'anthropic' | 'openai_compat' | 'fake'
  base_url: string | null
  api_key_env: string | null
}

export interface ModelInfo {
  id: string
  provider: string
  input_per_m: number
  output_per_m: number
  cache_write_per_m: number | null
  cache_read_per_m: number | null
  context: number | null
  /** An image or video model (priced per image or per second): kept out of the chat model pickers. */
  media: boolean
}

export type KeyState = 'saved' | 'env' | 'none' | 'not_needed'
export type ModelSource = 'shared' | 'local'

export interface SettingsProvider {
  name: string
  kind: ProviderInfo['kind']
  base_url: string | null
  api_key_env: string | null
  source: ModelSource
  local: boolean
  key: KeyState
}

export interface SettingsModel {
  provider: string
  id: string
  input_per_m: number | null
  output_per_m: number | null
  cache_write_per_m: number | null
  cache_read_per_m: number | null
  per_image: number | null
  per_input_image: number | null
  per_second: PerSecond
  source: ModelSource
  shadows_shared: boolean
  priced: boolean
  /** A hosted model marked free: every price is 0 and cannot be edited. */
  free: boolean
}

/** USD per second of video: one number, or one per resolution label as the provider spells it. */
export type PerSecond = number | Record<string, number> | null

export interface SettingsModels {
  providers: SettingsProvider[]
  models: SettingsModel[]
  errors: { shared: string | null; local: string | null }
}

/** Every price a model has. A PUT replaces them all, so a save always sends the full set. */
export interface ModelPrices {
  input_per_m: number | null
  output_per_m: number | null
  cache_write_per_m: number | null
  cache_read_per_m: number | null
  per_image: number | null
  per_input_image: number | null
  per_second: PerSecond
}

export interface ModelsResponse {
  providers: ProviderInfo[]
  models: ModelInfo[]
}

export interface WorkflowResult {
  workflow: Workflow
  issues: ValidationIssue[]
}

export interface RunDetail {
  run: RunRecord
  events: RunEvent[]
  /** The budget question this run is waiting on, else null. */
  budget_ping?: BudgetPing | null
  /** The run's serving nodes, while it is live. */
  services?: ServingInfo[]
}

export interface ServingInfo {
  node_id: string
  addresses: Record<string, string>
  requests: number
  exposed: { port: number; reach: string }[]
  /** ISO time the service stops by itself, else null. */
  stop_at: string | null
}

export interface BudgetPing {
  id: number
  budget_usd: number
  spent: number
}

export interface Limits {
  budget_usd: number | null
  ceiling_usd: number | null
  /** Ids of the nodes that can cost money. */
  paid_nodes: string[]
}

export interface StartRunOptions {
  step?: boolean
  from_node?: string | null
  continue_downstream?: boolean
  parent_run_id?: string | null
}

export interface NodeHistoryEntry {
  run_id: string
  iteration: number
  status: string | null
  error: string | null
  started_at: number | null
  finished_at: number | null
  usage: Record<string, unknown> | null
  outputs: Record<string, unknown> | null
}

/** `GET /api/workflows/{slug}/nodes/{id}/last-run`: the node's latest finished execution. */
export interface LastRun {
  run_id: string
  iteration: number
  status: string
  started_at: number | null
  finished_at: number | null
  inputs: Record<string, unknown> | null
  outputs: Record<string, unknown> | null
  error: string | null
  logs: { ts: number; level: string; message: string }[]
  tool_calls: { ts: number; tool: string; arguments: Record<string, unknown>; outputs?: Record<string, unknown>; error?: string }[]
  /** The LLM node that called this one as a tool, if it ran that way. */
  called_by: string | null
}

export type OperatorMode = 'edit' | 'monitor'

export type OperatorAgent = 'claude_code' | 'opencode' | 'codex'

export type SuperState = 'stopped' | 'starting' | 'idle' | 'busy'

export interface SuperStatus {
  state: SuperState
  pid: number | null
  started_at: number | null
  /** Its MCP server is connected: messages from the Operators reach it. */
  channel: boolean
  session_id: string | null
  /** Messages from Operators it has not been given yet. */
  unread: number
  /** Workflows handed to the owner by an incident (only the poll of `GET /api/super` carries it). */
  handed?: number
  /** The dogs-out switch: approvals in edit workflows go to the reviewer. */
  dogs?: boolean
  /** Why the switch cannot be turned on now; null when it can. */
  dogs_blocked?: string | null
  /** The only thing that keeps the switch off is that the super-operator is not running. */
  dogs_needs_start?: boolean
}

/** A mechanical scan's finding on a request, as the reviewer saw it. */
export interface ReviewFlag {
  id?: number
  rule: string
  /** Which block or field: "code", "why", "node:fetch", ... */
  where: string
  /** 1-based line in that block; null for a free-text field. */
  line: number | null
  text: string
}

export type ReviewState = 'waiting' | 'reviewing' | 'approved' | 'rejected' | 'passed' | 'returned' | 'owner'

/** One approval request the reviewer was given while the dogs were out. Reasons, flags and note are
 * model and request text: shown only as plain text. */
export interface Review {
  id: number
  kind: 'proposal' | 'write' | 'test'
  ref: number
  slug: string
  state: ReviewState
  verdict: string | null
  reasons: string[]
  flags: ReviewFlag[]
  note: string | null
  model: string | null
  cost: number
  created: number
  decided: number | null
}

export interface IncidentNote {
  id: number
  at: number
  kind: 'run' | 'note' | 'fix' | 'handed' | 'message'
  text: string
  run_id: string | null
}

export interface Incident {
  id: number
  slug: string
  state: 'open' | 'handed' | 'closed'
  attempts: number
  failures: number
  opened: number
  closed: number | null
  closed_by: string | null
  reason: string | null
  run_id: string | null
  notes: IncidentNote[]
}

/** A workflow and its Operator, as the super-operator sees it. */
export interface SuperOperatorRow {
  slug: string
  name: string
  state: 'stopped' | 'starting' | 'idle' | 'busy' | 'disconnected'
  agent: string
  mode: string
  pending_wakes: number
}

export interface OperatorStatus {
  agent: OperatorAgent
  model: string
  /** False when the agent never raises permission menus (OpenCode): the phone hides its choice buttons. */
  has_menus: boolean
  mode: OperatorMode
  wake_on_run_end: boolean
  /** disconnected: the session runs, but its harness MCP server went away after reporting. */
  state: 'stopped' | 'starting' | 'idle' | 'busy' | 'disconnected'
  pid: number | null
  session_id: string | null
  started_at: number | null
  pending_wakes: number
  open_escalations: number
  /** The live session's OS user; null while stopped. */
  os_user: string | null
  /** The OS user a Start runs as (HARNESS_OPERATOR_OS_USER), known while stopped too. */
  runs_as: string | null
  /** The spending cap per OpenCode Start in dollars; null means no cap. */
  cap_usd: number | null
}

export interface TelegramStatus {
  configured: boolean
  paired: boolean
  bot: string | null
  chat: string | null
  pairing_code: string | null
  error: string | null
}

export interface GitHubStatus {
  configured: boolean
  repo: string | null
  default_auth: TicketAuth
  error: string | null
}

export interface WorkflowChanged {
  type: 'workflow_changed'
  revision: number
  by: 'owner' | 'operator'
  workflow: Workflow
}

export type ProposalStatus = 'pending' | 'approved' | 'rejected' | 'failed'

export interface ProposalCase {
  why: string
  reach: string
  effect: 'read' | 'write'
}

export interface LibrarySpec {
  name: string
  title: string
  description: string
  inputs?: { name: string; type: string; description: string }[]
  outputs?: { name: string; type: string }[]
  config_schema?: Record<string, unknown>
  effect: 'read' | 'write'
  secrets: string[]
  packages: string[]
  code: string
  network?: boolean
  lan?: boolean
  host_ports?: number[]
  /** Ids of the paid services the node reports use of. */
  services?: string[]
  /** A master spec: the drafts inside it, by key; each publishes as its own node version. */
  drafts?: Record<string, LibrarySpec>
}

export interface SecretStatus {
  name: string
  set: boolean
}

export interface SecretsResponse {
  secrets: SecretStatus[]
}

/** A row of GET /api/library. */
export interface LibraryRow {
  name: string
  version: number
  type: string
  title: string
  description: string
  effect: 'read' | 'write'
  secrets: SecretStatus[]
  packages: string[]
  /** Slugs of the saved workflows with a node of this version. */
  used_by: string[]
  last_ran: number | null
  proposal: { case: ProposalCase; replaces: number | null } | null
  proposed_by: string
  approved_at: number
  /** The registry entry; null for an unsorted name. */
  family?: string | null
  variant?: string | null
  registry_name?: string
}

export type TestStatus = 'waiting' | 'rejected' | 'running' | 'passed' | 'failed' | 'error'

/** One rule of an expectation: exactly one key is set. */
export interface TestRule {
  equals?: unknown
  contains?: string
  matches?: string
  present?: boolean
  schema?: Record<string, unknown>
}

/** A check whose output is "(sites)" is the expected-sites check: its `actual` is the unexpected hosts. */
export interface TestCheck {
  output: string
  expected: TestRule
  actual?: unknown
  ok: boolean
  note?: string
}

/** `reached` is null when not recorded (approved network). A host only refused has no
 * connections or bytes; `refused` is how many times it was refused (absent when never). */
export interface TestReached {
  host: string
  connections?: number
  bytes_up?: number
  bytes_down?: number
  refused?: number
}

export interface TestGranted {
  lan: boolean
  host_ports: number[]
}

/** A row of GET /api/tests/{id}. */
export interface TestRecord {
  id: number
  workflow_slug: string
  body: {
    target: { spec?: LibrarySpec; library?: { name: string; version: number } }
    inputs: Record<string, unknown>
    expected: Record<string, TestRule>
    config: Record<string, unknown>
    sites?: string[] | null
  }
  spec_hash: string | null
  status: TestStatus
  run_id: string | null
  outputs: Record<string, unknown> | null
  checks: TestCheck[] | null
  reached: TestReached[] | null
  /** What the owner granted a draft that asked for the home network or this machine's ports
   * (its sites were not recorded then); null otherwise. */
  granted?: TestGranted | null
  /** The tail of the node's log, one line per line. */
  log: string | null
  /** A waiting test's lines on where it reaches a local service directly (a port, the home network
   * or a key it names), as the approval page has them; only the waiting list carries it. */
  overlaps?: string[]
  /** The real Storage folders a waiting test reads (read-only); only the waiting list carries it. */
  storage_reads?: TestStorageRead[]
  /** What the node wrote to its scratch Storage folders, per port; a last entry `{more}` counts files not listed. */
  written?: TestWritten
  error: string | null
  cost: number | null
  created: number
  decided_at: number | null
  via: string | null
  finished_at: number | null
}

export interface TestStorageRead {
  port: string
  storage_id: string
  title: string
  kind: 'managed' | 'folder' | string
  /** Why the folder can no longer be given (the Storage node changed or went); then `kind` may be ''. */
  problem?: string
}

export type TestWritten = Record<string, ({ name: string; size: number } | { more: number })[]>

/** The test a node proposal carries (what the proposal row shows of it). */
export interface ProposalTest {
  id: number
  status: TestStatus | 'missing'
  inputs?: Record<string, unknown>
  expected?: Record<string, TestRule>
  checks?: TestCheck[] | null
  outputs?: Record<string, unknown> | null
  reached?: TestReached[] | null
  granted?: TestGranted | null
  written?: TestWritten
  log?: string | null
  cost?: number | null
}

export interface LibraryVersionFull {
  spec: LibrarySpec
  version: number
}

/** A row of the proposals table: `code` is the texts a code proposal would approve. */
export interface Proposal {
  id: number
  workflow_slug: string
  kind: 'code' | 'node' | 'master' | 'limits' | 'registry' | 'sites' | 'group' | 'service_stop' | 'box_agent' | 'profile' | DeployProposalKind
  body: {
    /** Absent on a limits or registry proposal. */
    case?: ProposalCase
    node_id?: string
    spec?: LibrarySpec
    replaces?: number | null
    /** Providers the proposal's new services name that Settings lacks (a node proposal). */
    new_providers?: Record<string, ProviderFields>
    /** A limits proposal: the new budget and ceiling (null leaves a limit unset) and why. */
    budget_usd?: number | null
    ceiling_usd?: number | null
    reason?: string
    /** A node proposal's place in the registry (absent for an unsorted name). */
    family?: string
    variant?: string
    family_description?: string
    /** A registry proposal: each library name's new family and variant, and the new families' descriptions. */
    assign?: Record<string, { family: string; variant: string }>
    families?: Record<string, string>
    /** A registry proposal, as the registry stood when it was made: the entries it moves, the descriptions it changes. */
    /** A group proposal: the nodes it puts into one plain box, the box's title and why. */
    nodes?: string[]
    title?: string
    why?: string
    /** A sites proposal: the service, the sites it wants, and (as stored) the sites it had. */
    service?: string
    sites?: string[]
    /** A profile proposal: the actions it had (null for a new profile). A box agent proposal: the box's agent it replaces. */
    was?: Record<string, { family: string; variant: string }> | string[] | BoxAgent | null
    /** A box agent proposal: the box's path and the profile it gets (null removes the agent), with instructions. */
    node?: string
    profile?: string | null
    instructions?: string
    /** A profile proposal: the profile and the actions it would allow. */
    name?: string
    actions?: string[]
    /** A service stop proposal: the run whose service `node_id` stops, `minutes` after approval. */
    run_id?: string
    minutes?: number
    families_was?: Record<string, string>
    /** A master proposal: the box of the proposing workflow it moves, or the nodes it groups. */
    box?: string | null
    group_nodes?: string[] | null
    /** A master proposal: the numbers its page shows; approving sends them back unchanged. */
    versions?: MasterVersions
  }
  code: string[] | null
  status: ProposalStatus
  reason: string | null
  error: string | null
  created: number
  decided_at: number | null
  via: string | null
  /** A node proposal's declared services; a decided one may carry only `{id, state}` for a deleted service. */
  services?: ProposalService[]
  /** A node proposal: the registry name its version gets, e.g. `image-render[comfyui][v2]`. */
  registry_name?: string
  /** A node proposal: the test it passed; `missing` once pruned; null when proposed before tests were required. */
  test?: ProposalTest | null
  /** A master proposal: each version its approval publishes, in order (drafts, groups inside, the master). */
  versions?: ProposalVersion[]
  /** A master proposal: what happens to the proposing workflow's box; null when it moves none. */
  moves?: string | null
  /** A master proposal: every change it makes inside the box, against what it replaces; null for a new box. */
  changes?: string[] | null
  /** A master proposal: each draft inside, where it runs, what it publishes as and the version it replaces. */
  drafts?: MasterDraft[]
  /** An approve response that changed nothing: why. The proposal is still pending. */
  not_applied?: string
}

/** The numbers a master proposal publishes, as stored: the master's, each draft's, each group's (by path). */
export interface MasterVersions {
  master: number
  drafts: Record<string, number>
  groups: Record<string, number>
}

export interface MasterDraft {
  key: string
  paths: string[]
  name: string
  registry_name: string
  /** The versions its code is compared with: what the box runs at those paths, else the library's latest. */
  against: { paths: string[]; version: number; source: 'box' | 'latest' }[]
  services: ProposalService[]
  /** `limits: …` when not the defaults, else empty; the same for `Time limit: N min`. */
  limits: string
  time_limit: string
}

export interface ProposalVersion {
  registry_name: string
  version: number
}

export interface ServiceFields {
  title?: string
  charge?: 'hour' | 'unit'
  unit?: string | null
  per?: number
  price?: number | null
  key?: string | null
  provider?: string | null
  gpu?: GpuSpec | null
}

export interface GpuSpec {
  type: string
  count: number
}

export type ProviderKind = 'plain' | 'runpod'

export interface ProviderFields {
  title?: string
  kind?: ProviderKind
  key?: string | null
}

export interface ProposalService extends ServiceFields {
  id: string
  /** new: approving adds it to Settings; conflict: Settings has it already and keeps its own price. */
  state: 'existing' | 'new' | 'conflict'
  existing?: ServiceFields
  note?: string
  /** The provider's kind, title and state; null for a service without one. */
  provider_kind?: ProviderKind | null
  provider_title?: string | null
  provider_state?: 'existing' | 'new' | null
  /** The sites the service may reach, when known. */
  sites?: string[]
  /** A local service: no price; `where` says where it is. */
  local?: boolean
  where?: string
}

/** A row of the tickets list; an unreadable file has only `id` (null when the name has no number), `file` and the status. */
export interface TicketRow {
  id: number | null
  file: string
  status: string
  unreadable?: true
  title?: string
  kind?: string
  stage?: 'design' | 'plan' | null
  filed_by?: string
  workflow?: string
  run_id?: string | null
  filed_at?: string
  closed_by?: string | null
}

export interface TicketRevision {
  n: number
  author: 'operator' | 'owner'
  at: string
  title: string
  body: string
}

export interface TicketReturn {
  after: number
  at: string
  notes: string
}

export type TicketAuth = 'subscription' | 'api'

export interface Ticket extends TicketRow {
  body?: string
  issue?: string | null
  pr?: string | null
  merge_commit?: string | null
  auth?: TicketAuth | null
  dismissed?: string | null
  pr_closed_unmerged?: boolean
  pr_title?: string | null
  branch?: string | null
  design_path?: string | null
  design_commit?: string | null
  plan_path?: string | null
  plan_commit?: string | null
  route?: 'routine' | 'actions' | 'codespace' | null // codespace: only builds started by 0.4.0 or older
  session_url?: string | null
  launch_error?: string | null
  preview_url?: string | null
  preview_commit?: string | null
  preview_status?: PreviewState | null
  preview_tests?: string | null
  design?: { n: number; title: string; body: string } | null
  revisions?: TicketRevision[]
  returns?: TicketReturn[]
}

/** What approving a plan ticket would commit, and the revision it was built from. */
export interface TicketApproval {
  stage: 'design' | 'plan'
  branch: string
  path: string
  revision: number
}

export type BuildVia = 'auto' | 'actions'

export type PreviewState = 'starting' | 'ready' | 'failed' | 'stopped'

/** GET /api/tickets/{id}/preview. login_url holds a secret token: use it only as a link target. */
export interface PreviewStatus {
  status: PreviewState | null
  url: string | null
  login_url: string | null
  commit: string | null
  tests: string | null
}

export interface CodespacesConfig {
  claude_token: boolean
  separate_github_token: boolean
}

export interface RoutineStatus {
  configured: boolean
  routine_id: string | null
}

/** What goes to GitHub for a ticket, and the revision it was built from. */
export interface TicketOutgoing {
  title: string
  body: string
  labels: string[]
  revision: number
}

export interface StorageFile {
  name: string
  size: number
  modified: number // epoch seconds
  kind: 'image' | 'audio' | 'video' | 'text' | 'other'
}

export interface StorageListing {
  files: StorageFile[]
  total: number
  cut: boolean
}

export interface SandboxStatus {
  available: boolean
  network: boolean
  reason: string | null
  /** Why network nodes cannot run; null when they can. */
  network_reason: string | null
}

export interface LeftoverStorage {
  slug: string
  node_id: string
  size: number
}

export type ServiceKeyState = 'set' | 'none' | 'not_needed'

export interface ServiceEntry {
  id: string
  title: string
  charge: 'hour' | 'unit'
  unit: string | null
  per: number
  price: number | null
  key: string | null
  provider?: string | null
  gpu?: GpuSpec | null
  sites?: string[]
  source: ModelSource
  key_state: ServiceKeyState
}

export interface ProviderEntry {
  id: string
  title: string
  kind: ProviderKind
  key: string | null
  source: ModelSource
  key_state: ServiceKeyState
}

export interface ProviderBody {
  title: string
  kind: ProviderKind
  key: string | null
  file: ModelSource
  create?: boolean
}

export type LocalSettingValue = string | number | boolean

export interface LocalServiceEntry {
  id: string
  title: string
  address: string
  note: string
  settings: Record<string, LocalSettingValue>
  key: string | null
  test_settings: Record<string, LocalSettingValue>
  test_key: string | null
  tests: 'key' | 'open'
  host: string
  port: number
  /** Where it is: `this machine`, or the network it sits on. */
  where: string
  key_state: ServiceKeyState
  test_key_state: ServiceKeyState
  /** Why its tests cannot run yet; null when they can. */
  test_problem: string | null
  /** Why a real run cannot use it yet; null when it can. */
  run_problem: string | null
}

export interface LocalServiceBody {
  title: string
  address: string
  note: string
  settings: Record<string, LocalSettingValue>
  key: string | null
  test_settings: Record<string, LocalSettingValue>
  test_key: string | null
  tests: 'key' | 'open'
  create?: boolean
}

export interface ServicesResponse {
  providers: ProviderEntry[]
  services: ServiceEntry[]
  local_services?: LocalServiceEntry[]
  errors: string[]
}

export interface ServiceBody {
  title: string
  charge: 'hour' | 'unit'
  unit: string | null
  per: number
  price: number | null
  key: string | null
  provider?: string | null
  gpu?: GpuSpec | null
  sites?: string[]
  file: ModelSource
  create?: boolean
}

/** A row of GET /api/destinations; the secret is write-only and never comes back. */
export interface Destination {
  name: string
  url: string
}

/** A build of GET /api/packages; times are unix seconds. */
export interface PackageBuild {
  slug: string
  version: number
  revision: number
  built_at: number
  size: number
  manifest: { nodes?: unknown[]; left_out?: string[]; [key: string]: unknown }
}

/** A row of GET /api/packages/instances; times are unix seconds, null before the first beat. */
export interface PackageInstance {
  name: string
  slug: string
  version: number
  state: 'ok' | 'failing' | 'silent'
  created_at: number
  last_beat_at: number | null
  last_ok_at: number | null
}

// ---------------------------------------------------------------- deployer: servers (Settings → Deployed)

/** A server's state as `GET /api/deployer/servers` gives it; `local` (this machine) is `new` or `connected`. */
export type DeployServerState = 'new' | 'scanned' | 'connected' | 'host_key_changed' | 'unreachable' | 'setup_old' | 'unknown'

/** One server. The owner gets the address, port and pinned fingerprint; the row named `local` is this machine. */
/** One service a server lists: where it answers from there, or that it is not on that server. */
export interface ServerService {
  id: string
  address: string | null
  takes_key: boolean
  absent: boolean
}

/** One named, read-only folder a server lists. */
export interface ServerFolder {
  name: string
  path: string
}

export interface DeployServer {
  name: string
  state: DeployServerState
  address?: string
  port?: number
  fingerprint?: string | null
  /** Where this server's packages reach TeamAI; needed before a deploy there. */
  teamai_url?: string | null
  helper?: number | null
  created_at?: number
  /** The services this server lists; absent on "this machine". */
  services?: ServerService[]
  /** The folders this server lists; absent on "this machine". */
  folders?: ServerFolder[]
}

/** What the deploy command's `info` answers. */
export interface DeployServerInfo {
  helper: number
  distro: string
  python: string
  bwrap?: boolean
  passt?: boolean
  linger?: boolean
  disk_free_mb?: number
}

/** A confirm or a test: the row after it, with `info` on success or `error` when the server did not answer. */
export interface DeployServerCheck extends DeployServer {
  info?: DeployServerInfo
  error?: string
}

/** The listener for servers outside the tailnet: what was asked for, and whether it is bound now. */
export interface DeployListener {
  enabled: boolean
  port: number | null
  running: boolean
}

/** This machine's setup through the desktop password prompt: its last lines of output. */
export interface LocalSetupResult {
  ok: boolean
  output: string
}

// ---------------------------------------------------------------- deployer: packages (Settings → Deployed)

/** A deployment's state; the `…ing` ones are an operation running now. */
export type DeploymentState =
  | 'deploying'
  | 'updating'
  | 'pushing'
  | 'removing'
  | 'stopping'
  | 'starting'
  | 'deployed'
  | 'stopped'
  | 'failed'

/** A row of `GET /api/deployer/deployments`: a package on a server (`local` is this machine). */
export interface Deployment {
  server: string
  slug: string
  version: number
  previous: number | null
  port: number | null
  listen_tailnet: boolean | number
  instance: string | null
  agents: { provider: string; model?: string | null } | null
  state: DeploymentState | string
  /** The step an operation is at (`copying`, `waiting for the first heartbeat`…). */
  step: string | null
  /** Why it failed; on a deployed row, a note (a version not removed, a rollback). */
  error: string | null
  /** The service's last log lines, kept when it failed. */
  log: string[]
  updated_at: number
  /** The last version that sent a heartbeat. */
  healthy_version: number | null
  health: PackageInstance | null
  /** The owner's: webhooks whose old secret this deployment still holds (accepted until a push sends it the new one). */
  held?: string[]
  /** The owner's: the destinations through which it posts to those webhooks (where the new secret goes). */
  held_destinations?: string[]
  /** The owner's: whether the backend would start it (a stopped row, or a failed one cut short on the version that ran). */
  can_start?: boolean
  /** The owner's: an update is accepted to any version above this one; null when none is. */
  update_above?: number | null
  /** The ids of the services whose key was sent to the server (never the keys). */
  local_keys?: string[]
}

/** What the deploy dialog shows before a deploy or an update. */
export interface DeployPreview {
  summary: string
  keys_needed: string[]
  /** The providers the package's agents may use; empty when it has no agent steps or box agents. */
  agent_providers: string[]
  /** Per agents provider, the models the package's config/models.yaml lists: the only ones it can run. */
  agent_models?: Record<string, string[]>
  problems: string[]
}

export interface DeployAgentsChoice {
  provider: string
  model?: string | null
}

/** One run of a deployed package, read from its server. */
export interface DeployRun {
  id: string
  start: number | null
  end: number | null
  status: string
  error: string | null
}

/** One event of a deployed package's run. */
export interface DeployRunEvent {
  type?: string
  node_id?: string | null
  ts?: number
  payload?: unknown
  [key: string]: unknown
}

/** The deploy, update, settings push and remove proposals. */
export type DeployProposalKind = 'deploy' | 'update' | 'settings_push' | 'remove'

/** Their stored bodies: names only, never a key's value. */
export interface DeployProposalBody {
  server: string
  version?: number
  listen_tailnet?: boolean
  agents_provider?: string | null
  agents_model?: string | null
  /** A settings push: the key names to paste. */
  keys?: string[]
  destinations?: boolean
  rotate_hook?: boolean
  from_version?: number | null
}
