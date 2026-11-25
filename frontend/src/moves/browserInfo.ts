/**
 * What this browser offers the body tracker, read here and never sent anywhere: the WebGL
 * renderer and whether WebGPU has an adapter (vendor and architecture when it says).
 */
export interface BrowserInfo {
  webgl: string
  webgpu: { available: boolean; detail: string }
}

function webglRenderer(): string {
  try {
    const gl = (document.createElement('canvas').getContext('webgl') ?? null) as WebGLRenderingContext | null
    if (!gl) return 'not available'
    const ext = gl.getExtension('WEBGL_debug_renderer_info')
    const name = ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER)
    return typeof name === 'string' && name ? name : 'unknown'
  } catch {
    return 'not available'
  }
}

interface GpuLike {
  requestAdapter: () => Promise<{ info?: { vendor?: string; architecture?: string } } | null>
}

async function webgpu(): Promise<BrowserInfo['webgpu']> {
  const gpu = (navigator as unknown as { gpu?: GpuLike }).gpu
  if (!gpu) return { available: false, detail: '' }
  try {
    const adapter = await gpu.requestAdapter()
    if (!adapter) return { available: false, detail: 'no adapter' }
    const detail = [adapter.info?.vendor, adapter.info?.architecture].filter(Boolean).join(' ')
    return { available: true, detail }
  } catch {
    return { available: false, detail: 'adapter request failed' }
  }
}

export async function readBrowserInfo(): Promise<BrowserInfo> {
  return { webgl: webglRenderer(), webgpu: await webgpu() }
}
