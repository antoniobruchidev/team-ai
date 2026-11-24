import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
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
