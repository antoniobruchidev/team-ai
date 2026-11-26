#!/usr/bin/env node
/**
 * Puts Google's MediaPipe models where the gesture tracker loads them from: the Hand Landmarker
 * (float16, version 1) at public/assets/gestures/hand_landmarker.task and the Pose Landmarker
 * (full, float16, version 1) at public/assets/gestures/pose_landmarker_full.task.
 * Runs before `npm run dev` and `npm run build`. The files are not committed (they are git-ignored).
 *
 * Each model's expected size and SHA-256 are fixed here and checked on every run, cached file included.
 * They are never taken from a download: if Google's file ever changes, setup fails and a person
 * decides. The download goes to a temporary file beside the target and is moved into place only
 * after it matches.
 */
import { createHash } from 'node:crypto'
import { createReadStream } from 'node:fs'
import { mkdir, rename, rm, stat, writeFile } from 'node:fs/promises'
import { basename, dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

export const MODEL_URL =
  'https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task'
export const MODEL_SHA256 = 'fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1'
export const MODEL_SIZE = 7819105
export const MODEL_PATH = fileURLToPath(new URL('../public/assets/gestures/hand_landmarker.task', import.meta.url))

export const POSE_MODEL_URL =
  'https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_full/float16/1/pose_landmarker_full.task'
export const POSE_MODEL_SHA256 = '5134a3aad27a58b93da0088d431f366da362b44e3ccfbe3462b3827a839011b1'
export const POSE_MODEL_SIZE = 9398198
export const POSE_MODEL_PATH = fileURLToPath(new URL('../public/assets/gestures/pose_landmarker_full.task', import.meta.url))

/** Every model the tracker loads, in the order they are prepared. */
export const MODELS = [
  { name: 'hand', url: MODEL_URL, sha256: MODEL_SHA256, size: MODEL_SIZE, dest: MODEL_PATH },
  { name: 'pose', url: POSE_MODEL_URL, sha256: POSE_MODEL_SHA256, size: POSE_MODEL_SIZE, dest: POSE_MODEL_PATH },
]

const sha256File = (path) =>
  new Promise((resolve, reject) => {
    const h = createHash('sha256')
    createReadStream(path)
      .on('error', reject)
      .on('data', (c) => h.update(c))
      .on('end', () => resolve(h.digest('hex')))
  })

/** Throws unless `path` has the expected size and digest. */
export async function verifyModel(path, { sha256 = MODEL_SHA256, size = MODEL_SIZE } = {}) {
  const st = await stat(path)
  if (st.size !== size) throw new Error(`${path} is ${st.size} bytes, expected ${size}`)
  const got = await sha256File(path)
  if (got !== sha256) throw new Error(`${path} has SHA-256 ${got}, expected ${sha256}`)
}

/**
 * Makes sure a verified model is at `dest`; downloads it with `fetchImpl` when it is missing or
 * does not match. Returns 'cached' or 'downloaded'. Throws an actionable error otherwise.
 */
export async function prepareModel({
  dest = MODEL_PATH,
  url = MODEL_URL,
  sha256 = MODEL_SHA256,
  size = MODEL_SIZE,
  fetchImpl = globalThis.fetch,
  log = (m) => console.log(m),
} = {}) {
  try {
    await verifyModel(dest, { sha256, size })
    return 'cached'
  } catch (e) {
    if (e?.code !== 'ENOENT') log(`gesture model: cached file rejected (${e.message}); downloading again`)
  }
  await mkdir(dirname(dest), { recursive: true })
  const tmp = join(dirname(dest), `.${basename(dest)}.${process.pid}.tmp`)
  try {
    let res
    try {
      res = await fetchImpl(url)
    } catch (e) {
      throw new Error(`could not download ${url}: ${e?.message ?? e}`)
    }
    if (!res.ok) throw new Error(`could not download ${url}: HTTP ${res.status}`)
    await writeFile(tmp, Buffer.from(await res.arrayBuffer()))
    try {
      await verifyModel(tmp, { sha256, size })
    } catch (e) {
      throw new Error(`the downloaded model does not match the pinned digest: ${e.message}`)
    }
    await rename(tmp, dest)
    return 'downloaded'
  } catch (e) {
    await rm(tmp, { force: true })
    await rm(dest, { force: true }) // never leave an unverified model where the app loads it
    throw new Error(
      `gesture model setup failed: ${e.message}\n` +
        `Check the network, or place the file by hand at ${dest} ` +
        `(SHA-256 ${sha256}, ${size} bytes, from ${url}). Do not change the pinned digest to make it pass.`,
    )
  }
}

/** Prepares every model in turn (the first failure stops it); returns how each one went. */
export async function prepareModels({ models = MODELS, fetchImpl = globalThis.fetch, log = (m) => console.log(m) } = {}) {
  const out = []
  for (const { url, sha256, size, dest } of models) out.push(await prepareModel({ dest, url, sha256, size, fetchImpl, log }))
  return out
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  prepareModels().then(
    (how) =>
      MODELS.forEach((m, i) =>
        console.log(`gesture model (${m.name}): ${how[i] === 'cached' ? 'verified' : 'downloaded and verified'}`),
      ),
    (e) => {
      console.error(e.message)
      process.exit(1)
    },
  )
}
