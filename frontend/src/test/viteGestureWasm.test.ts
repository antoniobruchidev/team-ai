// @vitest-environment node
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { describe, expect, it, vi } from 'vitest'
import { gestureWasm } from '../../vite.config'

type Middleware = (req: { url?: string }, res: unknown, next: () => void) => void

function middlewareOf(dir: string): Middleware {
  let mw: Middleware | null = null
  const plugin = gestureWasm(dir)
  const hook = plugin.configureServer as (server: unknown) => void
  hook({ middlewares: { use: (fn: Middleware) => (mw = fn) } })
  return mw!
}

describe('the gesture WASM dev middleware', () => {
  it('passes a request on, without throwing, when the package directory is missing', () => {
    const mw = middlewareOf(join(tmpdir(), 'no-such-tasks-vision-wasm-dir'))
    const next = vi.fn()
    expect(() => mw({ url: '/assets/gestures/wasm/vision_wasm_internal.wasm' }, {}, next)).not.toThrow()
    expect(next).toHaveBeenCalledTimes(1)
  })

  it('ignores paths outside its prefix', () => {
    const mw = middlewareOf(join(tmpdir(), 'no-such-tasks-vision-wasm-dir'))
    const next = vi.fn()
    mw({ url: '/src/main.tsx' }, {}, next)
    expect(next).toHaveBeenCalledTimes(1)
  })
})
