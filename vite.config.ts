import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  build: {copyPublicDir: false, rollupOptions: {input: {studio: 'index.html', motion: 'motion-stage.html'}}},
  server: {
    host: '127.0.0.1',
    port: 5211,
    strictPort: true,
    proxy: { '/api': { target: 'http://127.0.0.1:5212', changeOrigin: false } },
  },
  preview: { host: '127.0.0.1', port: 5210, strictPort: true },
})
