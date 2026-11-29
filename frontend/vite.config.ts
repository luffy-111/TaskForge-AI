import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { fileURLToPath, URL } from 'node:url'
import { devMockPlugin } from './mock/devApiPlugin'

export default defineConfig(({ mode }) => ({
  plugins: [vue(), ...(mode === 'mock' ? [devMockPlugin()] : [])],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    port: 5173,
    strictPort: true,
    proxy:
      mode === 'mock'
        ? undefined
        : {
            '/api': {
              target: process.env.VITE_API_PROXY_TARGET ?? 'http://localhost:8000',
              changeOrigin: true,
            },
            '/health': {
              target: process.env.VITE_API_PROXY_TARGET ?? 'http://localhost:8000',
              changeOrigin: true,
            },
          },
  },
}))
