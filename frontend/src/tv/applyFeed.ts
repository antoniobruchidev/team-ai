import type { MediaResolver } from '../api/client'
import { initialRunData, applyEvent, nodeTitle, settle, isLive, useRun } from '../store/run'
import { deepEqual } from '../store/merge'
import { useWorkflow } from '../store/workflow'
import type { RunEvent, RunRecord } from '../types'
import { useTvCameraStore } from './camera'
import { PROTOCOL_VERSIONS, type TvMessage, type TvStatus } from './protocol'

export interface Applied {
  status?: TvStatus
  changed?: string[]
}

/** Replaces the run data with `run`'s events applied. Set directly: `useRun.attach` would fetch and
 * open a stream, and the TV only reads the feed. */
function setRun(run: RunRecord | null, events: RunEvent[]): void {
  if (!run) {
    useRun.setState({ ...initialRunData(), connection: 'closed', error: null })
    return
  }
  const title = (id: string) => nodeTitle(id, run)
  let data = { ...initialRunData(), run, status: run.status }
  for (const e of events) data = applyEvent(data, e, title)
  data = isLive(run.status) ? { ...data, status: run.status } : settle(data, run.status)
  useRun.setState({ ...data, connection: isLive(run.status) ? 'live' : 'closed', error: null })
}

/** Turns one feed message into the canvas stores' state. Never calls a store action that saves or
 * fetches (`applyRemote` toasts and refetches ports and approvals, so state is set directly). */
export function applyTvMessage(m: TvMessage, media: Map<string, string>): Applied {
  switch (m.type) {
    case 'hello':
      useTvCameraStore.getState().reset() // a new feed: its camera follows its snapshot
      return PROTOCOL_VERSIONS.includes(m.v) ? {} : { status: 'too_old' }
    case 'gone':
      return { status: 'gone' }
    case 'keepalive':
    case 'file_handed':
      return {}
    case 'media':
      media.set(m.key, `data:${m.mime};base64,${m.data}`)
      return {}
    case 'snapshot': {
      useWorkflow.setState({
        workflow: m.workflow,
        revision: m.workflow.revision,
        registry: m.registry,
        portsByNode: m.ports ?? {},
        issues: [],
        selectedId: null,
        dirty: false,
        saving: false,
        openPath: [],
        openBoxes: {},
      })
      setRun(m.run, m.events)
      return { status: 'live' }
    }
    case 'workflow_changed': {
      const before = new Map((useWorkflow.getState().workflow?.nodes ?? []).map((n) => [n.id, n]))
      const changed = m.workflow.nodes.filter((n) => !deepEqual(before.get(n.id), n)).map((n) => n.id)
      useWorkflow.setState({
        workflow: m.workflow,
        revision: m.workflow.revision,
        ...(m.ports ? { portsByNode: m.ports } : {}),
      })
      return { changed }
    }
    case 'run_attached':
      setRun(m.run, m.events)
      return {}
    case 'camera':
      useTvCameraStore.getState().set(m)
      return {}
    case 'run_event': {
      const run = useRun.getState().run
      if (!run || run.id !== m.run_id) return {}
      useRun.setState((s) => applyEvent(s, m.event, (id) => nodeTitle(id, run)))
      return {}
    }
    default:
      return {} // a message a newer TeamAI sends that this page does not know
  }
}

/** A 1×1 transparent GIF: what a relayed TV shows for media it has no preview of. */
export const NO_MEDIA = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7'

/** Resolves media from the feed's inline previews (the cast relay cannot fetch URLs). Never null: a miss is
 * NO_MEDIA, so the API client never falls back to an owner URL. */
export function inlineMediaResolver(media: Map<string, string>): MediaResolver {
  return (kind, _slug, a, b) => {
    const key = kind === 'handed' ? `file:${a}` : `storage:${a}:${b}`
    return media.get(key) ?? NO_MEDIA
  }
}
