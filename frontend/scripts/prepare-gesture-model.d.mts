// Types for prepare-gesture-model.mjs (imported by its tests).
export const MODEL_URL: string
export const MODEL_SHA256: string
export const MODEL_SIZE: number
export const MODEL_PATH: string
export function verifyModel(path: string, pin?: { sha256?: string; size?: number }): Promise<void>
export function prepareModel(opts?: {
  dest?: string
  url?: string
  sha256?: string
  size?: number
  fetchImpl?: (url: string) => Promise<Response>
  log?: (message: string) => void
}): Promise<'cached' | 'downloaded'>
export const POSE_MODEL_URL: string
export const POSE_MODEL_SHA256: string
export const POSE_MODEL_SIZE: number
export const POSE_MODEL_PATH: string
export interface ModelPin {
  name: string
  url: string
  sha256: string
  size: number
  dest: string
}
export const MODELS: ModelPin[]
export function prepareModels(opts?: {
  models?: ModelPin[]
  fetchImpl?: (url: string) => Promise<Response>
  log?: (message: string) => void
}): Promise<('cached' | 'downloaded')[]>
