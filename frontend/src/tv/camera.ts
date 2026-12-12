// The TV's camera as the feed's `camera` message sets it: which boxes are open and which node is focused.
import { create } from 'zustand'
import type { BoxData } from '../api/client'
import type { NodePorts } from '../store/workflow'
import type { TvCamera } from './protocol'

interface TvCameraState {
  path: string[]
  focus: string | null
  boxes: BoxData[]
  ports: Record<string, NodePorts>
  set(m: TvCamera): void
  reset(): void
}

const WHOLE = { path: [], focus: null, boxes: [], ports: {} }

export const useTvCameraStore = create<TvCameraState>((set) => ({
  ...WHOLE,
  set: (m) => set({ path: m.path, focus: m.focus, boxes: m.boxes, ports: m.ports }),
  reset: () => set({ ...WHOLE }),
}))
