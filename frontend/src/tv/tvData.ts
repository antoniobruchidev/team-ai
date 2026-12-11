// What a Display window reads on the TV instead of the owner's API (`setTvData` in api/client.ts).
import type { TvData } from '../api/client'
import type { LastRun, RunEvent } from '../types'
import type { TvMessage } from './protocol'

const enc = encodeURIComponent

/** Direct mode: the TV token's read routes. */
export function directTvData(origin: string, token: () => string): TvData {
  const get = async <T>(path: string): Promise<T> => {
    const res = await fetch(`${origin}${path}?tv=${enc(token())}`)
    if (!res.ok) throw new Error(`${res.status} ${path}`)
    return (await res.json()) as T
  }
  return {
    nodeLastRun: (_slug, nodeId) => get<LastRun | null>(`/api/tv/nodes/${enc(nodeId)}/last-run`),
    blob: (runId, blobId) => get<{ value: unknown }>(`/api/tv/runs/${enc(runId)}/blobs/${enc(blobId)}`),
  }
}

/** Relay mode: each node's last finished execution, built from the run events the feed already delivered.
 * Limit: the relay cannot fetch, so a value stored as a blob (a large input) resolves to nothing and the
 * window shows what it can without it. */
export interface RelayTvData extends TvData {
  /** Takes one feed message; call it before the page applies the message, so a window it opens finds its data. */
  apply(m: TvMessage): void
}

export function relayTvData(): RelayTvData {
  const started = new Map<string, { run_id: string; iteration: number; started_at: number; inputs: Record<string, unknown> }>()
  let last = new Map<string, LastRun>()

  const event = (e: RunEvent) => {
    const id = e.node_id
    if (!id) return
    const p = e.payload ?? {}
    if (e.type === 'node_started') {
      const inputs = p.inputs && typeof p.inputs === 'object' ? (p.inputs as Record<string, unknown>) : {}
      started.set(id, { run_id: e.run_id, iteration: e.iteration ?? 1, started_at: e.ts, inputs })
    } else if (e.type === 'node_finished' || e.type === 'node_failed') {
      const s = started.get(id)
      const failed = e.type === 'node_failed'
      last.set(id, {
        run_id: e.run_id,
        iteration: e.iteration ?? s?.iteration ?? 1,
        status: failed ? 'failed' : 'completed',
        started_at: s?.started_at ?? null,
        finished_at: e.ts,
        inputs: s?.inputs ?? null,
        outputs: failed ? null : ((p.outputs ?? {}) as Record<string, unknown>),
        error: failed ? String(p.error ?? 'failed') : null,
        logs: [],
        tool_calls: [],
        called_by: null,
      })
    }
  }

  return {
    apply(m) {
      if (m.type === 'snapshot') {
        started.clear()
        last = new Map()
        m.events.forEach(event)
      } else if (m.type === 'run_attached') {
        started.clear()
        m.events.forEach(event)
      } else if (m.type === 'run_event') event(m.event)
    },
    nodeLastRun: async (_slug, nodeId) => last.get(nodeId) ?? null,
    blob: async () => ({ value: null }),
  }
}
