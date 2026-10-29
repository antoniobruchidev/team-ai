import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    port: 7441,
    strictPort: true,
    allowedHosts: ['.app.github.dev'],
    proxy: {
      '/api': 'http://localhost:7440',
      '/login': 'http://localhost:7440',
      '/ws': { target: 'ws://localhost:7440', ws: true },
    },
  },
})
