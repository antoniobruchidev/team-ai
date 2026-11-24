import { createReadStream, existsSync, readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import react from '@vitejs/plugin-react'
import { defineConfig, type Plugin } from 'vite'

// MediaPipe's WASM loader and binaries, from the locked @mediapipe/tasks-vision package, served
// from this origin at /assets/gestures/wasm/ (dev) and copied to dist/assets/gestures/wasm/ (build).
const WASM_DIR = fileURLToPath(new URL('./node_modules/@mediapipe/tasks-vision/wasm', import.meta.url))
const WASM_PATH = '/assets/gestures/wasm/'

export function gestureWasm(dir = WASM_DIR): Plugin {
  // No package directory (not installed yet): nothing to serve, and dev requests fall through.
  const files = () => (existsSync(dir) ? readdirSync(dir).filter((f) => f.endsWith('.js') || f.endsWith('.wasm')) : [])
  const type = (f: string) => (f.endsWith('.wasm') ? 'application/wasm' : 'text/javascript')
  return {
    name: 'gesture-wasm',
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const path = (req.url ?? '').split('?')[0]
        if (!path.startsWith(WASM_PATH)) return next()
        const name = path.slice(WASM_PATH.length)
        if (!files().includes(name)) return next()
        res.setHeader('Content-Type', type(name))
        createReadStream(join(dir, name)).pipe(res)
      })
    },
    generateBundle() {
      if (!existsSync(dir)) this.error(`${dir} is missing: run npm install`)
      for (const name of files()) {
        this.emitFile({ type: 'asset', fileName: `assets/gestures/wasm/${name}`, source: readFileSync(join(dir, name)) })
      }
    },
  }
}

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), gestureWasm()],
  server: {
    port: 7441,
    strictPort: true,
    allowedHosts: ['.app.github.dev'],
    // as on the backend's index.html: a page in the app's srcdoc frames cannot navigate its frame to the network
    headers: { 'Content-Security-Policy': "frame-src 'self' blob: data:" },
    proxy: {
      '/api': 'http://localhost:7440',
      '/login': 'http://localhost:7440',
      '/ws': { target: 'ws://localhost:7440', ws: true },
    },
  },
})
