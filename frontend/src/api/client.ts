import { setDeviceRefusal } from '../store/device'
import type { HandedFile } from '../store/handed'
import { type Handoff, type ShellStatus, useShell } from '../store/shell'
import { signedFetch, signedUrl } from './signIn'
import type {
  AgentProfile,
  Webhook,
  Destination,
  PackageBuild,
  PackageInstance,
  BoxAgent,
  GitHubStatus,
  InnerGraph,
  LastRun,
  LeftoverStorage,
  ModelPrices,
  ModelsResponse,
  ModelSource,
  ProviderBody,
  ServiceBody,
  ServicesResponse,
  LocalServiceBody,
  SettingsModels,
  NodeHistoryEntry,
  LibraryRow,
  LibrarySpec,
  LibraryVersionFull,
  NodeTypeInfo,
  OperatorAgent,
  OperatorMode,
  OperatorStatus,
  Incident,
  Review,
  SuperOperatorRow,
  SuperStatus,
  PortInfo,
  Limits,
  Proposal,
  ProposalStatus,
  RunDetail,
  TestRecord,
  SandboxStatus,
  StorageListing,
  RunRecord,
  RunSummary,
  SecretsResponse,
  StartRunOptions,
  TelegramStatus,
  BuildVia,
  PreviewStatus,
  RoutineStatus,
  CodespacesConfig,
  Ticket,
  TicketApproval,
  TicketAuth,
  TicketOutgoing,
  TicketRow,
  Workflow,
  WorkflowListItem,
  WorkflowResult,
  MasterVersions,
} from '../types'

export class ApiError extends Error {
  status: number
  detail: unknown
  constructor(status: number, detail: unknown) {
    super(typeof detail === 'string' ? detail : `HTTP ${status}`)
    this.status = status
    this.detail = detail
    this.name = 'ApiError'
  }
}

async function parse<T>(res: Response): Promise<T> {
  const text = await res.text()
  if (!res.ok) {
    let detail: unknown = text
    try {
      const parsed = JSON.parse(text)
      if (parsed && typeof parsed === 'object') detail = 'detail' in parsed ? parsed.detail : parsed
    } catch {
      // non-JSON body: keep raw text
    }
    const err = new ApiError(res.status, detail)
    const refusal = deviceRefusal(err)
    if (refusal) setDeviceRefusal(refusal) // forgotten or denied while the page was open
    throw err
  }
  return (text ? JSON.parse(text) : undefined) as T
}

/** Read-only mode (the TV): no call to the owner's API is sent at all, reads included (a relayed TV would
 * ask the owner's server for workflow paths). The TV reads through `TvData` and the media resolver instead. */
let readOnly = false
export const setReadOnly = (on: boolean) => {
  readOnly = on
}
function refuseReadOnly(method: string, path: string): void {
  if (readOnly) throw new Error(`read-only: ${method} ${path} not sent`)
}

async function request<T>(method: string, path: string, body?: unknown, extra?: Record<string, string>): Promise<T> {
  refuseReadOnly(method, path)
  const headers = { ...(body === undefined ? {} : { 'Content-Type': 'application/json' }), ...extra }
  const res = await signedFetch(path, {
    method,
    headers: Object.keys(headers).length ? headers : undefined,
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  return parse<T>(res)
}

/** The shell unlock for the routes it gates. Sent only there: every request carrying it counts as
 * shell activity and would keep the unlock alive. */
function unlockHeader(): Record<string, string> | undefined {
  const unlock = useShell.getState().unlock
  return unlock ? { 'X-Shell-Unlock': unlock } : undefined
}

/** A save or an approval that another device may make only with the shell unlocked, when it gives access to a new folder. The unlock
 * goes with it only once it was refused: every time it would keep the unlock alive. */
async function givingFolders<T>(save: (headers?: Record<string, string>) => Promise<T>): Promise<T> {
  try {
    return await save()
  } catch (err) {
    const unlock = unlockHeader()
    if (!unlock || !(err instanceof ApiError) || err.status !== 403) throw err
    return save(unlock)
  }
}

/** A clip's file name for the backend, which picks the format from the extension. */
function clipName(blob: Blob): string {
  const t = blob.type.toLowerCase()
  if (t.includes('mp4')) return 'clip.mp4'
  if (t.includes('ogg')) return 'clip.ogg'
  if (t.includes('wav')) return 'clip.wav'
  return 'clip.webm'
}

const enc = encodeURIComponent

/** A box's inside as `GET /api/workflows/{slug}/box/{path}` reads it. `optional`: the inputs whose
 * unwiring reaches no output. `registry_name` is set for a published (master) box. */
export interface BoxData {
  node: string
  type: string
  title: string
  published: boolean
  /** A published box's registry name, tagged with its agent's profile (`orders[docker][v2][watch]`). */
  registry_name: string | null
  agent?: BoxAgent | null
  optional: string[]
  graph: InnerGraph
}

/** One reply the operator captured; `at` is epoch seconds. Ids restart after a backend restart. */
export interface OperatorReply {
  id: number
  at: number
  text: string
  notable: boolean
  causes: string[]
}

/** A model id keeps its `/`: the backend route takes the rest of the path. */
const encPath = (id: string) => id.split('/').map(encodeURIComponent).join('/')
const SM = '/api/settings/models'
const SS = '/api/settings/services'

/** The voice endpoint's success body; `gesture` is set when the clip was a gesture command. */
export interface VoiceReply {
  text: string
  gesture?: { action: GestureVerb; status: GestureStatus }
}

/** Where a page that cannot call the owner's API (the TV) reads what a Display window shows; null: the API. */
export interface TvData {
  nodeLastRun(slug: string, nodeId: string): Promise<LastRun | null>
  blob(runId: string, blobId: string): Promise<{ value: unknown }>
}
let tvData: TvData | null = null
export const setTvData = (d: TvData | null) => {
  tvData = d
}

export const api = {
  nodes: () => request<NodeTypeInfo[]>('GET', '/api/nodes'),
  ports: (type: string, config: Record<string, unknown>) =>
    request<{ inputs: PortInfo[]; outputs: PortInfo[] }>('POST', `/api/nodes/${enc(type)}/ports`, { config }),
  models: () => request<ModelsResponse>('GET', '/api/models'),
  settingsModels: () => request<SettingsModels>('GET', SM),
  putProvider: (name: string, body: { kind: string; base_url: string | null; file: ModelSource; create?: boolean }) =>
    request<SettingsModels>('PUT', `${SM}/providers/${enc(name)}`, body),
  deleteProvider: (name: string) =>
    request<SettingsModels & { removed_models: number }>('DELETE', `${SM}/providers/${enc(name)}`),
  putModel: (provider: string, id: string, body: ModelPrices & { file: ModelSource; create?: boolean; free?: boolean }) =>
    request<SettingsModels>('PUT', `${SM}/models/${enc(provider)}/${encPath(id)}`, body),
  deleteModel: (provider: string, id: string) =>
    request<SettingsModels>('DELETE', `${SM}/models/${enc(provider)}/${encPath(id)}`),
  moveModels: (body: { provider: string; id: string | null; to: ModelSource }) =>
    request<SettingsModels>('POST', `${SM}/move`, body),
  putProviderKey: (name: string, key: string) =>
    request<SettingsModels>('PUT', `${SM}/providers/${enc(name)}/key`, { key }),
  deleteProviderKey: (name: string) => request<SettingsModels>('DELETE', `${SM}/providers/${enc(name)}/key`),
  reloadModels: () => request<SettingsModels>('POST', `${SM}/reload`),
  services: () => request<ServicesResponse>('GET', SS),
  reloadServices: () => request<ServicesResponse>('POST', `${SS}/reload`),
  putService: (id: string, body: ServiceBody) => request<ServicesResponse>('PUT', `${SS}/services/${enc(id)}`, body),
  deleteService: (id: string, forgetKey: boolean) =>
    request<ServicesResponse>('DELETE', `${SS}/services/${enc(id)}?forget_key=${forgetKey}`),
  putLocalService: (id: string, body: LocalServiceBody) =>
    request<ServicesResponse>('PUT', `${SS}/local/${enc(id)}`, body),
  deleteLocalService: (id: string, forgetKey: boolean) =>
    request<ServicesResponse>('DELETE', `${SS}/local/${enc(id)}?forget_key=${forgetKey}`),
  putLocalKey: (id: string, value: string) => request<ServicesResponse>('PUT', `${SS}/local/${enc(id)}/key`, { value }),
  deleteLocalKey: (id: string) => request<ServicesResponse>('DELETE', `${SS}/local/${enc(id)}/key`),
  putLocalTestKey: (id: string, value: string) =>
    request<ServicesResponse>('PUT', `${SS}/local/${enc(id)}/test-key`, { value }),
  deleteLocalTestKey: (id: string) => request<ServicesResponse>('DELETE', `${SS}/local/${enc(id)}/test-key`),
  moveService: (id: string, to: ModelSource) => request<ServicesResponse>('POST', `${SS}/move`, { id, to }),
  putServiceKey: (id: string, value: string) => request<ServicesResponse>('PUT', `${SS}/services/${enc(id)}/key`, { value }),
  deleteServiceKey: (id: string) => request<ServicesResponse>('DELETE', `${SS}/services/${enc(id)}/key`),
  putServiceProvider: (id: string, body: ProviderBody) => request<ServicesResponse>('PUT', `${SS}/providers/${enc(id)}`, body),
  deleteServiceProvider: (id: string, forgetKey: boolean) =>
    request<ServicesResponse>('DELETE', `${SS}/providers/${enc(id)}?forget_key=${forgetKey}`),
  moveServiceProvider: (id: string, to: ModelSource) => request<ServicesResponse>('POST', `${SS}/providers/move`, { id, to }),
  putServiceProviderKey: (id: string, value: string) =>
    request<ServicesResponse>('PUT', `${SS}/providers/${enc(id)}/key`, { value }),
  deleteServiceProviderKey: (id: string) => request<ServicesResponse>('DELETE', `${SS}/providers/${enc(id)}/key`),
  /** A workflow's budget and ceiling now. */
  workflowLimits: (slug: string) => request<Limits>('GET', `/api/workflows/${enc(slug)}/limits`),
  /** Sets the budget and ceiling (null clears one); a 422 carries the reason as a plain string. */
  setWorkflowLimits: (slug: string, budget_usd: number | null, ceiling_usd: number | null) =>
    request<Limits>('PUT', `/api/workflows/${enc(slug)}/limits`, { budget_usd, ceiling_usd }),
  /** A page of runs, newest first; `before` and `beforeId` are the oldest run already shown
   * (runs can share a start time, so the id breaks the tie). */
  runsPage: (slug: string, before?: number, beforeId?: string, limit = 50) =>
    request<RunSummary[]>(
      'GET',
      `/api/runs?workflow=${enc(slug)}&limit=${limit}` +
        (before === undefined ? '' : `&before=${before}`) +
        (beforeId === undefined ? '' : `&before_id=${enc(beforeId)}`),
    ),
  /** Answers a run's budget ping: keep running or stop; 409 when it is no longer open. */
  answerBudget: (runId: string, pingId: number, keep: boolean) =>
    request<Record<string, never>>('POST', `/api/runs/${enc(runId)}/budget/${pingId}`, { keep }),
  workflows: () => request<WorkflowListItem[]>('GET', '/api/workflows'),
  workflow: (slug: string) => request<WorkflowResult>('GET', `/api/workflows/${enc(slug)}`),
  /** The nodes whose code waits for the owner's approval. */
  workflowWaiting: (slug: string) => request<{ nodes: string[] }>('GET', `/api/workflows/${enc(slug)}/waiting`),
  createWorkflow: (name: string) => request<Workflow>('POST', '/api/workflows', { name }),
  importWorkflow: (doc: unknown) => givingFolders((h) => request<Workflow>('POST', '/api/workflows/import', doc, h)),
  /** The container data that goes with the workflow: one row per Storage wired into a Docker service. */
  workflowVolumes: (slug: string) =>
    request<{ node_id: string; title: string; bytes: number | null }[]>('GET', `/api/workflows/${enc(slug)}/volumes`),
  /** A Storage's container volume; 404 until its first run made one. */
  storageVolume: (slug: string, nodeId: string) =>
    request<{ bytes: number | null; cap_bytes: number; used_by: string | null }>(
      'GET', `/api/workflows/${enc(slug)}/storage/${enc(nodeId)}/volume`),
  deleteStorageVolume: (slug: string, nodeId: string) =>
    request<void>('DELETE', `/api/workflows/${enc(slug)}/storage/${enc(nodeId)}/volume`),
  deleteWorkflow: (slug: string) => request<void>('DELETE', `/api/workflows/${enc(slug)}`),
  renameWorkflow: (slug: string, name: string) =>
    request<{ workflow: Workflow; warnings: string[] }>('POST', `/api/workflows/${enc(slug)}/rename`, { name }),
  saveWorkflow: (wf: Workflow) => 
    givingFolders((h) => request<WorkflowResult>('PUT', `/api/workflows/${enc(wf.slug)}`, wf, h)),
  groupNodes: (slug: string, nodes: string[], title: string) =>
    request<{ workflow: Workflow; box: string }>('POST', `/api/workflows/${enc(slug)}/group`, { nodes, title }),
  ungroupNode: (slug: string, node: string) =>
    request<{ workflow: Workflow }>('POST', `/api/workflows/${enc(slug)}/ungroup`, { node }),
  /** A box's inside; `path` is its id, or a dotted path to a box nested in boxes (`outer.inner`). */
  box: (slug: string, path: string) => request<BoxData>('GET', `/api/workflows/${enc(slug)}/box/${enc(path)}`),
  agentProfiles: () =>
    request<{ profiles: AgentProfile[] }>('GET', '/api/agent-profiles').then((r) => r.profiles),
  /** Creates or replaces a profile; a refused name or action comes back as the server's message. */
  putAgentProfile: (name: string, actions: string[], tools: string[] = []) =>
    request<AgentProfile>('PUT', `/api/agent-profiles/${enc(name)}`, { actions, tools }),
  /** Refused (409) while a box's agent uses the profile. */
  deleteAgentProfile: (name: string) => request<{ deleted: string }>('DELETE', `/api/agent-profiles/${enc(name)}`),
  webhooks: () => request<{ webhooks: Webhook[] }>('GET', '/api/webhooks').then((r) => r.webhooks),
  /** Creates (the row comes back with its `secret`) or updates a webhook; a refusal is the server's message. */
  putWebhook: (name: string, slug: string, enabled: boolean) =>
    request<Webhook & { secret?: string }>('PUT', `/api/webhooks/${enc(name)}`, { slug, enabled }),
  /** `hint`: where to paste the new secret (a destination posting to it) so a push can end the old one's grace. */
  rotateWebhook: (name: string) =>
    request<{ secret: string; held_by?: string[]; destinations?: string[]; hint?: string | null }>(
      'POST',
      `/api/webhooks/${enc(name)}/rotate`,
    ),
  deleteWebhook: (name: string) => request<unknown>('DELETE', `/api/webhooks/${enc(name)}`),
  destinations: () => request<{ destinations: Destination[] }>('GET', '/api/destinations').then((r) => r.destinations),
  /** The secret is write-only; leave it out on an edit to keep the stored one. */
  putDestination: (name: string, url: string, secret?: string) =>
    request<Destination>('PUT', `/api/destinations/${enc(name)}`, secret ? { url, secret } : { url }),
  deleteDestination: (name: string) => request<unknown>('DELETE', `/api/destinations/${enc(name)}`),
  /** A refusal is an ApiError whose detail is `{ problems: string[] }`. */
  buildPackage: (slug: string) => request<PackageBuild>('POST', `/api/packages/${enc(slug)}`),
  packages: () => request<PackageBuild[]>('GET', '/api/packages'),
  /** The archive is owner-only; the session cookie rides a plain link, so this is its address. */
  packageArchiveUrl: (slug: string, version: number) => signedUrl(`/api/packages/${enc(slug)}/${version}/archive`),
  packageInstances: () => request<PackageInstance[]>('GET', '/api/packages/instances'),
  addPackageInstance: (name: string, slug: string, version: number) =>
    request<PackageInstance & { secret: string }>('POST', '/api/packages/instances', { name, slug, version }),
  deletePackageInstance: (name: string) => request<unknown>('DELETE', `/api/packages/instances/${enc(name)}`),
  startRun: (slug: string, opts: StartRunOptions = {}) =>
    request<RunRecord>('POST', `/api/workflows/${enc(slug)}/runs`, opts),
  run: (id: string) => request<RunDetail>('GET', `/api/runs/${enc(id)}`),
  runs: (slug: string) => request<RunSummary[]>('GET', `/api/runs?workflow=${enc(slug)}`),
  stopRun: (id: string) => request<Record<string, never>>('POST', `/api/runs/${enc(id)}/stop`),
  /** Stops one serving node of a live run; the rest of the run goes on. */
  stopService: (runId: string, nodeId: string) =>
    request<Record<string, never>>('POST', `/api/runs/${enc(runId)}/services/${enc(nodeId)}/stop`),
  stepRun: (id: string) => request<Record<string, never>>('POST', `/api/runs/${enc(id)}/step`),
  provideInput: (id: string, nodeId: string, value: unknown) =>
    request<Record<string, never>>('POST', `/api/runs/${enc(id)}/input`, { node_id: nodeId, value }),
  proposals: (status?: ProposalStatus) =>
    request<Proposal[]>('GET', status ? `/api/proposals?status=${status}` : '/api/proposals'),
  tickets: () => request<TicketRow[]>('GET', '/api/tickets'),
  ticket: (id: number) => request<Ticket>('GET', `/api/tickets/${id}`),
  editTicket: (id: number, title: string, body: string) =>
    request<Ticket>('PUT', `/api/tickets/${id}`, { title, body }),
  returnTicket: (id: number, notes: string) => request<Ticket>('POST', `/api/tickets/${id}/return`, { notes }),
  dismissTicket: (id: number, reason: string) => request<Ticket>('POST', `/api/tickets/${id}/dismiss`, { reason }),
  outgoingTicket: (id: number, auth: TicketAuth) =>
    request<TicketOutgoing>('GET', `/api/tickets/${id}/outgoing?auth=${enc(auth)}`),
  sendTicket: (id: number, auth: TicketAuth, revision: number) =>
    request<Ticket>('POST', `/api/tickets/${id}/send`, { auth, revision }),
  ticketApproval: (id: number) => request<TicketApproval>('GET', `/api/tickets/${id}/approval`),
  approveTicket: (id: number, revision: number) => request<Ticket>('POST', `/api/tickets/${id}/approve`, { revision }),
  reopenDesign: (id: number) => request<Ticket>('POST', `/api/tickets/${id}/reopen-design`),
  buildTicket: (id: number, auth: TicketAuth, via: BuildVia) =>
    request<Ticket>('POST', `/api/tickets/${id}/build`, { auth, via }),
  previewTicket: (id: number) => request<Ticket>('POST', `/api/tickets/${id}/preview`),
  previewStatus: (id: number) => request<PreviewStatus>('GET', `/api/tickets/${id}/preview`),
  stopPreview: (id: number) => request<Ticket>('POST', `/api/tickets/${id}/preview/stop`),
  /** Asks GitHub about the sent tickets; answers the ids that changed. */
  refreshTickets: () => request<number[]>('POST', '/api/tickets/refresh'),
  tests: (slug: string) => request<TestRecord[]>('GET', `/api/workflows/${enc(slug)}/tests`),
  /** Every test waiting for the owner, in every workflow. */
  waitingTests: () => request<TestRecord[]>('GET', '/api/tests?status=waiting'),
  test: (id: number) => request<TestRecord>('GET', `/api/tests/${id}`),
  approveTest: (id: number) => request<TestRecord>('POST', `/api/tests/${id}/approve`),
  rejectTest: (id: number) => request<TestRecord>('POST', `/api/tests/${id}/reject`),
  proposal: (id: number) => request<Proposal>('GET', `/api/proposals/${id}`),
  /** `versions`: a master proposal's numbers as the approving view shows them; other numbers are not applied. */
  approveProposal: (id: number, versions?: MasterVersions) =>
    givingFolders((h) => request<Proposal>('POST', `/api/proposals/${id}/approve`, versions ? { versions } : undefined, h)),
  rejectProposal: (id: number, reason: string) =>
    request<Proposal>('POST', `/api/proposals/${id}/reject`, { reason }),
  libraryVersion: (name: string, version: number) =>
    request<LibraryVersionFull>('GET', `/api/library/${enc(name)}/${version}`),
  library: () => request<LibraryRow[]>('GET', '/api/library'),
  createLibraryVersion: (spec: LibrarySpec) => request<LibraryVersionFull>('POST', '/api/library', spec),
  deleteLibraryVersion: (name: string, version: number) =>
    request<void>('DELETE', `/api/library/${enc(name)}/${version}`),
  secrets: () => request<SecretsResponse>('GET', '/api/secrets'),
  putSecret: (name: string, value: string) => request<void>('PUT', `/api/secrets/${enc(name)}`, { value }),
  decideWrite: (runId: string, approvalId: number, approve: boolean, reason: string) =>
    request<Record<string, never>>('POST', `/api/runs/${enc(runId)}/approvals/${approvalId}`, { approve, reason }),
  blob: (runId: string, blobId: string) =>
    tvData?.blob(runId, blobId) ?? request<{ value: unknown }>('GET', `/api/runs/${enc(runId)}/blobs/${enc(blobId)}`),
  nodeHistory: (slug: string, nodeId: string) =>
    request<NodeHistoryEntry[]>('GET', `/api/workflows/${enc(slug)}/nodes/${enc(nodeId)}/history`),
  nodeLastRun: (slug: string, nodeId: string) =>
    tvData?.nodeLastRun(slug, nodeId) ??
    request<LastRun | null>('GET', `/api/workflows/${enc(slug)}/nodes/${enc(nodeId)}/last-run`),
  /** Sends a recorded clip to the operator; answers the text that was heard ('' when nothing was), and the
   *  desktop's answer when the clip was a "start gestures" / "stop gestures" command. */
  sendVoice: async (slug: string, blob: Blob) => {
    const form = new FormData()
    form.append('audio', blob, clipName(blob))
    refuseReadOnly('POST', `/api/workflows/${enc(slug)}/operator/voice`)
    const res = await signedFetch(`/api/workflows/${enc(slug)}/operator/voice`, { method: 'POST', body: form })
    return parse<VoiceReply>(res)
  },
  /** Presses a menu key in the operator's terminal: '1'-'9' or 'esc'. */
  replies: (slug: string) => request<OperatorReply[]>('GET', `/api/workflows/${enc(slug)}/operator/replies`),
  sendKey: (slug: string, key: string) =>
    request<void>('POST', `/api/workflows/${enc(slug)}/operator/key`, { key }),
  handedFiles: (slug: string) => request<HandedFile[]>('GET', `/api/workflows/${enc(slug)}/files`),
  removeHandedFile: (slug: string, id: string) =>
    request<void>('DELETE', `/api/workflows/${enc(slug)}/files/${enc(id)}`),
  superStatus: () => request<SuperStatus>('GET', '/api/super'),
  /** Starting it, and letting the dogs out, carry the shell unlock: another device needs it. */
  startSuper: () => request<SuperStatus>('POST', '/api/super/start', undefined, unlockHeader()),
  stopSuper: () => request<SuperStatus>('POST', '/api/super/stop'),
  superIncidents: () => request<Incident[]>('GET', '/api/super/incidents'),
  clearIncident: (id: number) => request<Incident[]>('POST', `/api/super/incidents/${id}/clear`),
  superOperators: () => request<SuperOperatorRow[]>('GET', '/api/super/operators'),
  /** The dogs-out switch: on needs this machine or the shell unlock, off needs neither; answers the status. */
  setDogs: (on: boolean) => request<SuperStatus>('POST', '/api/super/dogs', { on }, on ? unlockHeader() : undefined),
  /** The newest reviews (at most 100), newest first. */
  superReviews: () => request<Review[]>('GET', '/api/super/reviews'),
  operator: (slug: string) => request<OperatorStatus>('GET', `/api/workflows/${enc(slug)}/operator`),
  startOperator: (slug: string) =>
    request<OperatorStatus>('POST', `/api/workflows/${enc(slug)}/operator/start`),
  stopOperator: (slug: string) =>
    request<OperatorStatus>('POST', `/api/workflows/${enc(slug)}/operator/stop`),
  setOperatorAgent: (slug: string, agent: OperatorAgent, model: string, capUsd: number | null) =>
    request<OperatorStatus>('PUT', `/api/workflows/${enc(slug)}/operator/agent`, { agent, model, cap_usd: capUsd }),
  operatorModels: () => request<string[]>('GET', '/api/operator/models'),
  setOperatorMode: (slug: string, mode: OperatorMode) =>
    request<OperatorStatus>('PUT', `/api/workflows/${enc(slug)}/operator/mode`, { mode }),
  acknowledge: (slug: string) =>
    request<{ acked: number }>('POST', `/api/workflows/${enc(slug)}/escalations/ack`),
  telegram: () => request<TelegramStatus>('GET', '/api/telegram'),
  configureTelegram: (botToken: string) =>
    request<TelegramStatus>('PUT', '/api/telegram', { bot_token: botToken }),
  forgetTelegram: () => request<void>('DELETE', '/api/telegram'),
  github: () => request<GitHubStatus>('GET', '/api/github'),
  configureGitHub: (token: string | undefined, defaultAuth: TicketAuth) =>
    request<GitHubStatus>('PUT', '/api/github', { token, default_auth: defaultAuth }),
  forgetGitHub: () => request<void>('DELETE', '/api/github'),
  routineStatus: () => request<RoutineStatus>('GET', '/api/build/routine'),
  configureRoutine: (routineId: string, token: string) =>
    request<RoutineStatus>('PUT', '/api/build/routine', { routine_id: routineId, token }),
  forgetRoutine: () => request<void>('DELETE', '/api/build/routine'),
  codespacesConfig: () => request<CodespacesConfig>('GET', '/api/codespaces/config'),
  saveCodespacesConfig: (body: { github_token: string }) =>
    request<CodespacesConfig>('PUT', '/api/codespaces/config', body),
  forgetCodespacesToken: (which: 'github_token') =>
    request<void>('DELETE', `/api/codespaces/config/${which}`),
  tokenNotice: () => request<{ due: boolean }>('GET', '/api/codespaces/token-notice'),
  closeTokenNotice: () => request<void>('DELETE', '/api/codespaces/token-notice'),
  applyToRun: (runId: string) =>
    request<{ revision: number }>('POST', `/api/runs/${enc(runId)}/apply`),
  emit: (runId: string, port: string, value: unknown, iteration?: number) =>
    request<Record<string, never>>('POST', `/api/runs/${enc(runId)}/emit`, { port, value, iteration }),
  done: (runId: string, iteration?: number) =>
    request<Record<string, never>>('POST', `/api/runs/${enc(runId)}/done`, { iteration }),
}

const storageBase = (slug: string, nodeId: string) => `/api/workflows/${enc(slug)}/storage/${enc(nodeId)}/files`

export const listStorage = (slug: string, nodeId: string) => request<StorageListing>('GET', storageBase(slug, nodeId))

export async function uploadStorage(slug: string, nodeId: string, file: File): Promise<void> {
  const form = new FormData()
  form.append('file', file, file.name)
  refuseReadOnly('POST', storageBase(slug, nodeId))
  await parse<unknown>(await signedFetch(storageBase(slug, nodeId), { method: 'POST', body: form }))
}

export const deleteStorageFile = (slug: string, nodeId: string, path: string) =>
  request<void>('DELETE', `${storageBase(slug, nodeId)}/${path.split('/').map(enc).join('/')}`)

/** Lets a page that cannot fetch media itself (the TV) answer media URLs; null falls back to the URL. */
export type MediaResolver = (kind: 'file' | 'thumb' | 'handed', slug: string, a: string, b?: string) => string | null
let mediaResolver: MediaResolver | null = null
export const setMediaResolver = (r: MediaResolver | null) => {
  mediaResolver = r
}

/** Where a stored file is served, signed in for `<img>`, `<audio>` and links alike. */
export const storageFileUrl = (slug: string, nodeId: string, path: string) =>
  mediaResolver?.('file', slug, nodeId, path) ??
  signedUrl(`${storageBase(slug, nodeId)}/${path.split('/').map(enc).join('/')}`)

/** A small JPEG of any stored file (image, video poster, or an icon), for previews; the file itself loads on click. */
export const storageThumbUrl = (slug: string, nodeId: string, path: string) =>
  mediaResolver?.('thumb', slug, nodeId, path) ??
  signedUrl(`${storageBase(slug, nodeId).replace(/\/files$/, '/thumbs')}/${path.split('/').map(enc).join('/')}`)

/** The reserved slug the super-operator's files and commands are stored under. */
export const SUPER_SLUG = 'super'

/** Where a file the Operator handed over is served. */
export const handedFileUrl = (slug: string, id: string) =>
  mediaResolver?.('handed', slug, id) ?? signedUrl(`/api/workflows/${enc(slug)}/files/${enc(id)}`)

export const getSandbox = () => request<SandboxStatus>('GET', '/api/sandbox')
export const listLeftoverStorage = () => request<LeftoverStorage[]>('GET', '/api/storage/leftover')
export const deleteLeftoverStorage = (slug: string, nodeId: string) =>
  request<void>('DELETE', `/api/storage/leftover/${enc(slug)}/${enc(nodeId)}`)

/** The text to show for a failed call: the server's `message` when the body has one. */
export const apiMessage = (err: unknown): string => {
  if (err instanceof ApiError && err.detail && typeof err.detail === 'object' && 'message' in err.detail) {
    return String((err.detail as { message: unknown }).message)
  }
  return err instanceof Error ? err.message : String(err)
}

// ---------------------------------------------------------------- deployer: servers (Settings → Deployed)
import type { DeployListener, DeployServer, DeployServerCheck, LocalSetupResult, ServerFolder, ServerService } from '../types'

/** The deployer's server routes; every one is the owner's. A refusal is an ApiError with the server's text. */
export const deployerApi = {
  servers: () => request<DeployServer[]>('GET', '/api/deployer/servers'),
  addServer: (name: string, address: string, port: number) =>
    request<DeployServer>('POST', '/api/deployer/servers', { name, address, port }),
  /** The script the owner runs once as root on the server. */
  setupScript: (name: string) =>
    request<{ script: string }>('GET', `/api/deployer/servers/${enc(name)}/setup`).then((r) => r.script),
  /** Connects and returns the server's ed25519 host-key fingerprint (`SHA256:…`), not yet pinned. */
  scan: (name: string) =>
    request<{ fingerprint: string }>('POST', `/api/deployer/servers/${enc(name)}/scan`).then((r) => r.fingerprint),
  /** Pins the scanned key when `fingerprint` is the one shown, then checks the connection through it. */
  confirm: (name: string, fingerprint: string) =>
    request<DeployServerCheck>('POST', `/api/deployer/servers/${enc(name)}/confirm`, { fingerprint }),
  test: (name: string) => request<DeployServerCheck>('POST', `/api/deployer/servers/${enc(name)}/test`),
  setTeamaiUrl: (name: string, teamai_url: string) =>
    request<DeployServer>('PUT', `/api/deployer/servers/${enc(name)}`, { teamai_url }),
  forget: (name: string) => request<void>('DELETE', `/api/deployer/servers/${enc(name)}`),
  putService: (server: string, id: string, body: { address?: string; takes_key?: boolean; absent?: boolean }) =>
    request<ServerService>('PUT', `/api/deployer/servers/${enc(server)}/services/${enc(id)}`, body),
  deleteService: (server: string, id: string) =>
    request<void>('DELETE', `/api/deployer/servers/${enc(server)}/services/${enc(id)}`),
  putFolder: (server: string, name: string, path: string) =>
    request<ServerFolder>('PUT', `/api/deployer/servers/${enc(server)}/folders/${enc(name)}`, { path }),
  deleteFolder: (server: string, name: string) =>
    request<void>('DELETE', `/api/deployer/servers/${enc(server)}/folders/${enc(name)}`),
  setupLocal: () => request<LocalSetupResult>('POST', '/api/deployer/local/setup'),
  listener: () => request<DeployListener>('GET', '/api/deployer/listener'),
  setListener: (enabled: boolean, port: number | null) =>
    request<DeployListener>('PUT', '/api/deployer/listener', port == null ? { enabled } : { enabled, port }),
}

// ---------------------------------------------------------------- deployer: packages (Settings → Deployed)
import type { DeployAgentsChoice, Deployment, DeployPreview, DeployRun, DeployRunEvent } from '../types'

/** The deployer's package operations. Pasted keys travel only in a request body, never in a URL. */
export const deployOpsApi = {
  deployments: () => request<Deployment[]>('GET', '/api/deployer/deployments'),
  preview: (server: string, slug: string, version: number, agentsProvider?: string | null) =>
    request<DeployPreview>(
      'GET',
      `/api/deployer/preview?server=${enc(server)}&slug=${enc(slug)}&version=${version}` +
        (agentsProvider ? `&agents_provider=${enc(agentsProvider)}` : ''),
    ),
  /** One call: the owner's click is the approval. The operation then runs on its own; poll `deployments`. */
  deploy: (body: {
    server: string
    slug: string
    version: number
    listen_tailnet: boolean
    agents: DeployAgentsChoice | null
    keys: Record<string, string>
  }) => request<Proposal>('POST', '/api/deployer/deploy', body),
  update: (body: { server: string; slug: string; version: number; keys: Record<string, string> }) =>
    request<Proposal>('POST', '/api/deployer/update', body),
  push: (body: { server: string; slug: string; keys: Record<string, string>; destinations: boolean; rotate_hook: boolean }) =>
    request<Proposal>('POST', '/api/deployer/push', body),
  remove: (server: string, slug: string) => request<Proposal>('POST', '/api/deployer/remove', { server, slug }),
  stop: (server: string, slug: string) => request<unknown>('POST', `/api/deployer/${enc(server)}/${enc(slug)}/stop`),
  start: (server: string, slug: string) => request<unknown>('POST', `/api/deployer/${enc(server)}/${enc(slug)}/start`),
  /** Stops tracking a deployment whose server is gone for good; the server is never contacted. */
  forget: (server: string, slug: string) =>
    request<{ forgotten: string }>('POST', `/api/deployer/${enc(server)}/${enc(slug)}/forget`),
  runs: (server: string, slug: string) =>
    request<{ runs: DeployRun[]; truncated?: boolean }>('GET', `/api/deployer/${enc(server)}/${enc(slug)}/runs`),
  run: (server: string, slug: string, runId: string) =>
    request<{ events: DeployRunEvent[]; truncated?: boolean }>(
      'GET',
      `/api/deployer/${enc(server)}/${enc(slug)}/runs/${enc(runId)}`,
    ),
  hookSecret: (server: string, slug: string) =>
    request<{ secret: string }>('GET', `/api/deployer/${enc(server)}/${enc(slug)}/hook-secret`).then((r) => r.secret),
  /** The bytes of stored data a remove deletes, read from the server. */
  size: (server: string, slug: string) =>
    request<{ data_bytes: number }>('GET', `/api/deployer/${enc(server)}/${enc(slug)}/size`).then((r) => r.data_bytes),
  /** Approves a deploy, update or settings push proposal with the keys pasted on the page and the agents' choice. */
  approve: (id: number, keys: Record<string, string>, agents: DeployAgentsChoice | null) =>
    request<Proposal>('POST', `/api/proposals/${id}/approve`, agents ? { keys, agents } : { keys }),
}

// ---------------------------------------------------------------- devices (Settings → Devices)
export type DeviceStatus = 'pending' | 'allowed' | 'denied'
/** A row of GET /api/devices; times are epoch seconds. */
export interface Device {
  id: string
  name: string
  status: DeviceStatus
  first_seen: number
  last_seen: number
  user_agent: string
  tailscale_login: string | null
  returned_after_silence: boolean
  ip: string
}

/** The owner's device routes. A refusal is an ApiError; `isShellLocked` spots Task 7's unlock demand. */
export const devicesApi = {
  list: () => request<Device[]>('GET', '/api/devices'),
  allow: (id: string, name: string) =>
    request<Device>('POST', `/api/devices/${enc(id)}/allow`, { name }, unlockHeader()),
  deny: (id: string) => request<Device>('POST', `/api/devices/${enc(id)}/deny`),
  rename: (id: string, name: string) => request<Device>('POST', `/api/devices/${enc(id)}/rename`, { name }),
  forget: (id: string) => request<void>('DELETE', `/api/devices/${enc(id)}`),
  /** The new remote token, returned once. */
  rotate: () =>
    request<{ remote_token: string }>('POST', '/api/devices/rotate', undefined, unlockHeader()).then((r) => r.remote_token),
  /** A new owner token; no browser stays signed in, this one neither. */
  signOutBrowsers: () => request<void>('POST', '/api/devices/sign-out-browsers', undefined, unlockHeader()),
  /** `typed`: the owner typed `base`, which then wins over the backend's HARNESS_PUBLIC_URL. `loopback`
   *  says the link only works on this machine; `public_url` is the backend's setting, to prefill with. */
  pairCode: (base?: string, typed = false) =>
    request<{ code: string; url: string; loopback?: boolean; public_url?: string | null }>(
      'POST', '/api/devices/pair-code', base ? (typed ? { base, typed } : { base }) : undefined, unlockHeader()),
  /** Ends a device's shell lockout (five wrong passwords). Never one's own, from another device. */
  clearLockout: (id: string) =>
    request<{ cleared: string }>('POST', `/api/devices/${enc(id)}/clear-lockout`, undefined, unlockHeader()),
}

/** The shell lock and the commands the Operator hands over (spec Part 3). */
export const shellApi = {
  state: () => request<ShellStatus>('GET', '/api/shell/state'),
  unlock: (password: string) =>
    request<{ unlock: string }>('POST', '/api/shell/unlock', { password }).then((r) => r.unlock),
  /** Ends this tab's unlock on the server; the device's other tabs keep theirs. */
  lock: (unlock: string | null) =>
    request<void>('POST', '/api/shell/lock', undefined, unlock ? { 'X-Shell-Unlock': unlock } : undefined),
  /** The same when the page is going away: the request outlives it. */
  lockLeaving: (unlock: string): void => {
    void signedFetch('/api/shell/lock', { method: 'POST', keepalive: true, headers: { 'X-Shell-Unlock': unlock } }).catch(() => undefined)
  },
  list: (slug: string) => request<Handoff[]>('GET', `/api/workflows/${enc(slug)}/shell`, undefined, unlockHeader()),
  get: (slug: string, id: string) =>
    request<Handoff>('GET', `/api/workflows/${enc(slug)}/shell/${enc(id)}`, undefined, unlockHeader()),
  /** Closes the session: a running command is hung up, a waiting one never runs. */
  close: (slug: string, id: string) =>
    request<Handoff>('DELETE', `/api/workflows/${enc(slug)}/shell/${enc(id)}`, undefined, unlockHeader()),
}

/** The `error` of a refusal's detail, when it has one. */
export function errorCode(err: unknown): string | null {
  if (!(err instanceof ApiError)) return null
  const e = err.detail && typeof err.detail === 'object' ? (err.detail as { error?: unknown }).error : null
  return typeof e === 'string' ? e : null
}

/** The refusal a device gets until the owner allows it: `device_pending` or `device_denied`. */
export function deviceRefusal(err: unknown): 'device_pending' | 'device_denied' | null {
  if (!(err instanceof ApiError) || err.status !== 403) return null
  const e = err.detail && typeof err.detail === 'object' ? (err.detail as { error?: unknown }).error : null
  return e === 'device_pending' || e === 'device_denied' ? e : null
}

/** A 403 `shell_locked`: the shell must be unlocked first (`ShellUnlock`). */
export function isShellLocked(err: unknown): boolean {
  if (!(err instanceof ApiError) || err.status !== 403) return false
  const d = err.detail
  return !!d && typeof d === 'object' && (d as { error?: unknown }).error === 'shell_locked'
}

// ---------------------------------------------------------------- canvas gestures (desktop tab ↔ phone voice)

export type GestureVerb = 'start' | 'stop'
/** The desktop tab's answer to a command; the phone shows it. */
/** tracking_failed / tracking_slow: hand tracking could not load, or not in time (no camera was asked). */
export type GestureStatus =
  | 'active'
  | 'stopped'
  | 'permission_required'
  | 'unavailable'
  | 'tracking_failed'
  | 'tracking_slow'
/** The tab's own camera state, sent with every poll so a new lease starts from it. */
export type GestureSession = 'idle' | 'starting' | 'active'
export interface GestureCommand {
  id: string
  action: GestureVerb
}

const gestureBase = (slug: string, tab: string) => `/api/workflows/${enc(slug)}/canvas-gestures/${enc(tab)}`

/** The desktop canvas's gesture routes. A poll refreshes the tab's five-second lease and hands out the
 *  waiting command (the same id until it is acked). */
export const gesturesApi = {
  poll: async (slug: string, tab: string, session: GestureSession, signal?: AbortSignal) => {
    refuseReadOnly('POST', `${gestureBase(slug, tab)}/poll`)
    const res = await signedFetch(`${gestureBase(slug, tab)}/poll`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session }),
      signal,
    })
    return parse<{ command: GestureCommand | null }>(res)
  },
  ack: (slug: string, tab: string, id: string, status: GestureStatus) =>
    request<void>('POST', `${gestureBase(slug, tab)}/ack`, { id, status }),
  /** Drops the tab's lease now. Fire and forget, also when the page is going away: a beacon could not sign in. */
  disconnect: (slug: string, tab: string) => {
    const url = `${gestureBase(slug, tab)}/disconnect`
    if (readOnly) return
    void signedFetch(url, { method: 'POST', keepalive: true }).catch(() => undefined)
  },
}
