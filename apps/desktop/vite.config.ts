import { fileURLToPath, URL } from 'node:url'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: {
      '@fuckclassroom/plugin-ui-sdk': fileURLToPath(
        new URL('../../packages/plugin-ui-sdk/src/index.ts', import.meta.url),
      ),
    },
  },
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    headers: { 'X-Frame-Options': 'DENY' },
  },
  clearScreen: false,
})
