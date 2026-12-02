import { existsSync } from 'node:fs'
import { fileURLToPath, URL } from 'node:url'
import vue from '../../apps/desktop/node_modules/@vitejs/plugin-vue/dist/index.mjs'
import { defineConfig } from '../../apps/desktop/node_modules/vite/dist/node/index.js'

const fromRoot = (rel: string): string => fileURLToPath(new URL(rel, import.meta.url))

function resolvePkg(subpath: string): string {
  const localUrl = new URL(`./node_modules/${subpath}`, import.meta.url)
  if (existsSync(localUrl)) {
    return fileURLToPath(localUrl)
  }
  return fromRoot(`../../apps/desktop/node_modules/${subpath}`)
}

export default defineConfig({
  base: './',
  plugins: [vue()],
  resolve: {
    dedupe: ['vue'],
    alias: [
      {
        find: '@fuckclassroom/plugin-ui-sdk',
        replacement: fromRoot('../../packages/plugin-ui-sdk/src/index.ts'),
      },
      {
        find: '@fuckclassroom/ui-kit/tokens.css',
        replacement: fromRoot('../../packages/ui-kit/dist/styles/tokens.css'),
      },
      {
        find: '@fuckclassroom/ui-kit/styles.css',
        replacement: fromRoot('../../packages/ui-kit/dist/styles/components.css'),
      },
      {
        find: '@fuckclassroom/ui-kit',
        replacement: fromRoot('../../packages/ui-kit/dist/index.js'),
      },
      {
        find: /^vue$/,
        replacement: resolvePkg('vue/dist/vue.runtime.esm-bundler.js'),
      },
    ],
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: false,
    target: 'es2022',
    assetsDir: 'assets',
    rollupOptions: {
      output: {
        manualChunks: {
          vue: ['vue'],
        },
      },
    },
  },
  server: {
    host: '127.0.0.1',
    port: 5178,
    strictPort: true,
  },
  clearScreen: false,
})
