import type { BoxData } from '../api/client'
import type { NodeTypeInfo, RunEvent, RunRecord, Workflow } from '../types'
import type { NodePorts } from '../store/workflow'

/** Feed protocol versions this page understands. From version 2 on: the current one and the one before. */
export const PROTOCOL_VERSIONS: readonly number[] = [1]

export type TvStatus = 'connecting' | 'live' | 'dimmed' | 'gone' | 'too_old'

interface Base {
  v: number
}

export interface TvHello extends Base {
  type: 'hello'
  slug: string
}
export interface TvSnapshot extends Base {
  type: 'snapshot'
  workflow: Workflow
  registry: NodeTypeInfo[]
  ports: Record<string, NodePorts>
  run: RunRecord | null
  events: RunEvent[]
}
export interface TvRunAttached extends Base {
  type: 'run_attached'
  run: RunRecord
  events: RunEvent[]
}
export interface TvRunEvent extends Base {
  type: 'run_event'
  run_id: string
  event: RunEvent
}
export interface TvWorkflowChanged extends Base {
  type: 'workflow_changed'
  workflow: Workflow
  revision?: number | null
  ports?: Record<string, NodePorts>
}
export interface TvFileHanded extends Base {
  type: 'file_handed'
  file: Record<string, unknown>
}
export interface TvMedia extends Base {
  type: 'media'
  key: string
  mime: string
  data: string
}
/** Where the Operator points the TV: the open boxes (outermost first, each id relative to the level before), the
 * focused node's full path id (or none), one box per open level (`node` is its joined key) and the ports of the
 * innermost level's nodes by path id. Sent after `snapshot` and on every camera change. */
export interface TvCamera extends Base {
  type: 'camera'
  path: string[]
  focus: string | null
  boxes: BoxData[]
  ports: Record<string, NodePorts>
}
export interface TvKeepalive extends Base {
  type: 'keepalive'
}
export interface TvGone extends Base {
  type: 'gone'
}

export type TvMessage =
  | TvHello
  | TvSnapshot
  | TvRunAttached
  | TvRunEvent
  | TvWorkflowChanged
  | TvFileHanded
  | TvMedia
  | TvCamera
  | TvKeepalive
  | TvGone
