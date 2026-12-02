import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [react()],
  // Built into the Python package, which serves it.
  build: { outDir: '../nornir_sot/web/static', emptyOutDir: true },
  // `npm run dev`: the page from Vite, the API from a running nornir-sot-web.
  server: { proxy: { '/api': { target: 'http://127.0.0.1:8765', changeOrigin: true } } },
})
