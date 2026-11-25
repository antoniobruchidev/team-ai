/**
 * What the canvas needs of the owner's moves when a gestures session starts: the desktop moves'
 * examples, the desktop links and the desktop idle recording, as BodyFrames. The stored arrays
 * become Float32Arrays here and nowhere else; each frame gets its example's aspect (4/3 when the
 * example has none).
 */
import { ApiError, movesApi, type MoveExampleData } from '../api/client'
import type { BodyFrame } from './bodyTracker'
import type { MoveExamples } from './matcher'

export const DEFAULT_ASPECT = 4 / 3

export interface MoveSet {
  /** function id to move id */
  links: Record<string, string>
  moves: MoveExamples[]
  idle: BodyFrame[] | null
}

export function toBodyFrames(example: MoveExampleData): BodyFrame[] {
  const aspect = example.aspect ?? DEFAULT_ASPECT
  return example.frames.map((f) => ({
    t: f.t,
    pose: f.pose ? Float32Array.from(f.pose) : null,
    world: f.world ? Float32Array.from(f.world) : null,
    hands: f.hands.map((h) => ({ id: h.id, side: h.side, pts: Float32Array.from(h.pts) })),
    aspect,
  }))
}

export async function loadMoveSet(): Promise<MoveSet> {
  const list = await movesApi.list()
  const desktop = list.moves.filter((m) => m.place === 'desktop')
  const [full, idle] = await Promise.all([
    Promise.all(desktop.map((m) => movesApi.get(m.id))),
    list.idle.desktop
      ? movesApi.idle('desktop').catch((e: unknown) => {
          if (e instanceof ApiError && e.status === 404) return null
          throw e
        })
      : Promise.resolve(null),
  ])
  return {
    links: list.links.desktop ?? {},
    moves: full.map((m) => ({ id: m.id, examples: m.examples.map(toBodyFrames) })),
    idle: idle ? toBodyFrames(idle) : null,
  }
}
