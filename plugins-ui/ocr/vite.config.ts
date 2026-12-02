import { fileURLToPath, URL } from 'node:url'
import vue from '../../apps/desktop/node_modules/@vitejs/plugin-vue/dist/index.mjs'
import { defineConfig } from '../../apps/desktop/node_modules/vite/dist/node/index.js'

const fromRoot = (rel: string) => fileURLToPath(new URL(rel, import.meta.url))

export default defineConfig({
  base: './',
  plugins: [vue()],
  resolve: {
    alias: [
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
        find: '@fuckclassroom/plugin-ui-sdk',
        replacement: fromRoot('../../packages/plugin-ui-sdk/dist/index.js'),
      },
      {
        find: 'vue',
        replacement: fromRoot('../../apps/desktop/node_modules/vue/dist/vue.runtime.esm-bundler.js'),
      },
    ],
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    target: 'es2022',
    assetsDir: 'assets',
  },
  clearScreen: false,
})
