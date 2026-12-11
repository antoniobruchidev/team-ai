import { fileURLToPath } from 'node:url'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// The TV page (the Cast receiver): its own build, served under /tv/ next to TeamAI's TV routes.
export default defineConfig({
  plugins: [react()],
  base: '/tv/',
  build: {
    outDir: 'dist-tv',
    emptyOutDir: true,
    rollupOptions: { input: fileURLToPath(new URL('./tv.html', import.meta.url)) },
  },
})
