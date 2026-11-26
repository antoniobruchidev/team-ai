// @vitest-environment node
import { createHash } from 'node:crypto'
import { existsSync } from 'node:fs'
import { mkdtemp, readdir, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  MODEL_SHA256,
  MODEL_SIZE,
  MODEL_URL,
  MODELS,
  POSE_MODEL_PATH,
  POSE_MODEL_SHA256,
  POSE_MODEL_SIZE,
  POSE_MODEL_URL,
  prepareModel,
  prepareModels,
  verifyModel,
} from '../../scripts/prepare-gesture-model.mjs'

const good = Buffer.from('the real model bytes')
const pin = { sha256: createHash('sha256').update(good).digest('hex'), size: good.length }
const ok = (body: Buffer) => vi.fn(async () => new Response(new Uint8Array(body)))

let dir: string
let dest: string
beforeEach(async () => {
  dir = await mkdtemp(join(tmpdir(), 'gesture-model-'))
  dest = join(dir, 'assets', 'hand_landmarker.task')
})
afterEach(() => rm(dir, { recursive: true, force: true }))

describe('prepare-gesture-model', () => {
  it('pins the Google URL, digest and size from the plan', () => {
    expect(MODEL_URL).toBe(
      'https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task',
    )
    expect(MODEL_SHA256).toBe('fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1')
    expect(MODEL_SIZE).toBe(7819105)
  })

  it('downloads, verifies and moves the model into place', async () => {
    const fetchImpl = ok(good)
    expect(await prepareModel({ dest, ...pin, fetchImpl, log: () => {} })).toBe('downloaded')
    expect(fetchImpl).toHaveBeenCalledWith(MODEL_URL)
    expect(await readFile(dest)).toEqual(good)
    expect((await readdir(join(dir, 'assets'))).filter((f) => f.endsWith('.tmp'))).toEqual([])
  })

  it('rejects corrupted bytes of the right size and leaves no file behind', async () => {
    const bad = Buffer.from(good)
    bad[0] ^= 0xff
    await expect(prepareModel({ dest, ...pin, fetchImpl: ok(bad), log: () => {} })).rejects.toThrow(
      /does not match the pinned digest[\s\S]*Do not change the pinned digest/,
    )
    expect(existsSync(dest)).toBe(false)
    expect((await readdir(join(dir, 'assets'))).filter((f) => f.endsWith('.tmp'))).toEqual([])
  })

  it('rejects a truncated download', async () => {
    await expect(prepareModel({ dest, ...pin, fetchImpl: ok(good.subarray(1)), log: () => {} })).rejects.toThrow(
      /bytes, expected/,
    )
    expect(existsSync(dest)).toBe(false)
  })

  it('keeps a verified cached file without downloading', async () => {
    await prepareModel({ dest, ...pin, fetchImpl: ok(good), log: () => {} })
    const fetchImpl = ok(good)
    expect(await prepareModel({ dest, ...pin, fetchImpl, log: () => {} })).toBe('cached')
    expect(fetchImpl).not.toHaveBeenCalled()
  })

  it('re-hashes a cached file and replaces a corrupted one', async () => {
    await prepareModel({ dest, ...pin, fetchImpl: ok(good), log: () => {} })
    const bad = Buffer.from(good)
    bad[3] ^= 1
    await writeFile(dest, bad)
    await expect(verifyModel(dest, pin)).rejects.toThrow(/SHA-256/)
    const log = vi.fn()
    expect(await prepareModel({ dest, ...pin, fetchImpl: ok(good), log })).toBe('downloaded')
    expect(log).toHaveBeenCalledWith(expect.stringMatching(/cached file rejected/))
    expect(await readFile(dest)).toEqual(good)
  })

  it('fails setup with an actionable error when the download is missing', async () => {
    const fetchImpl = vi.fn(async () => new Response('gone', { status: 404 }))
    await expect(prepareModel({ dest, ...pin, fetchImpl, log: () => {} })).rejects.toThrow(
      /HTTP 404[\s\S]*place the file by hand/,
    )
    const offline = vi.fn(async () => {
      throw new TypeError('fetch failed')
    })
    await expect(prepareModel({ dest, ...pin, fetchImpl: offline, log: () => {} })).rejects.toThrow(
      /could not download[\s\S]*Check the network/,
    )
    expect(existsSync(dest)).toBe(false)
  })

  it('pins the pose model from the plan next to the hand model', () => {
    expect(POSE_MODEL_URL).toBe(
      'https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_full/float16/1/pose_landmarker_full.task',
    )
    expect(POSE_MODEL_SHA256).toBe('5134a3aad27a58b93da0088d431f366da362b44e3ccfbe3462b3827a839011b1')
    expect(POSE_MODEL_SIZE).toBe(9398198)
    expect(POSE_MODEL_PATH.replace(/\\/g, '/')).toMatch(/\/public\/assets\/gestures\/pose_landmarker_full\.task$/)
    expect(MODELS.map((m) => m.url)).toEqual([MODEL_URL, POSE_MODEL_URL])
    expect(MODELS[1]).toMatchObject({ sha256: POSE_MODEL_SHA256, size: POSE_MODEL_SIZE, dest: POSE_MODEL_PATH })
  })

  it('verifies the pose model like the hand model: corrupt and wrong-size files are rejected', async () => {
    const poseDest = join(dir, 'assets', 'pose_landmarker_full.task')
    const models = [
      { name: 'hand', url: MODEL_URL, dest, ...pin },
      { name: 'pose', url: POSE_MODEL_URL, dest: poseDest, ...pin },
    ]
    const bad = Buffer.from(good)
    bad[2] ^= 0xff
    // the hand file is good, the pose one corrupt
    const corrupt = vi.fn(async (url: string) => new Response(new Uint8Array(url === POSE_MODEL_URL ? bad : good)))
    await expect(prepareModels({ models, fetchImpl: corrupt, log: () => {} })).rejects.toThrow(
      /does not match the pinned digest[\s\S]*pose_landmarker_full/,
    )
    expect(existsSync(poseDest)).toBe(false)
    const short = vi.fn(async (url: string) => new Response(new Uint8Array(url === POSE_MODEL_URL ? good.subarray(2) : good)))
    await expect(prepareModels({ models, fetchImpl: short, log: () => {} })).rejects.toThrow(/bytes, expected/)
    expect(existsSync(poseDest)).toBe(false)
    // the real pin refuses bytes that are not Google's file
    await expect(
      prepareModel({ dest: poseDest, url: POSE_MODEL_URL, sha256: POSE_MODEL_SHA256, size: POSE_MODEL_SIZE, fetchImpl: ok(good), log: () => {} }),
    ).rejects.toThrow(/expected 9398198/)
    // both good: both in place, no temporary files left
    expect(await prepareModels({ models, fetchImpl: ok(good), log: () => {} })).toEqual(['cached', 'downloaded'])
    expect(await readFile(poseDest)).toEqual(good)
    expect((await readdir(join(dir, 'assets'))).filter((f) => f.endsWith('.tmp'))).toEqual([])
  })
})
