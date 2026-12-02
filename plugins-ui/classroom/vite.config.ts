import { existsSync } from 'node:fs'
import { fileURLToPath, pathToFileURL, URL } from 'node:url'
import type { PluginOption, UserConfig } from 'vite'

function resolveWorkspacePkg(subpath: string): string {
  const localUrl = new URL(`./node_modules/${subpath}`, import.meta.url)
  if (existsSync(localUrl)) {
    return fileURLToPath(localUrl)
  }
  return fileURLToPath(new URL(`../../apps/desktop/node_modules/${subpath}`, import.meta.url))
}

async function loadVuePlugin(): Promise<PluginOption> {
  const entry = resolveWorkspacePkg('@vitejs/plugin-vue/dist/index.mjs')
  const mod = (await import(pathToFileURL(entry).href)) as { default: () => PluginOption }
  return mod.default()
}

export default async function (): Promise<UserConfig> {
  const vuePlugin = await loadVuePlugin()
  return {
    base: './',
    plugins: [vuePlugin],
    resolve: {
      dedupe: ['vue'],
      alias: [
        {
          find: '@fuckclassroom/plugin-ui-sdk',
          replacement: fileURLToPath(
            new URL('../../packages/plugin-ui-sdk/src/index.ts', import.meta.url),
          ),
        },
        {
          find: '@fuckclassroom/ui-kit/tokens.css',
          replacement: fileURLToPath(
            new URL('../../packages/ui-kit/dist/styles/tokens.css', import.meta.url),
          ),
        },
        {
          find: '@fuckclassroom/ui-kit/styles.css',
          replacement: fileURLToPath(
            new URL('../../packages/ui-kit/dist/styles/components.css', import.meta.url),
          ),
        },
        {
          find: '@fuckclassroom/ui-kit',
          replacement: fileURLToPath(
            new URL('../../packages/ui-kit/dist/index.js', import.meta.url),
          ),
        },
        {
          find: /^vue$/,
          replacement: resolveWorkspacePkg('vue/dist/vue.runtime.esm-bundler.js'),
        },
        {
          find: /^hls\.js$/,
          replacement: resolveWorkspacePkg('hls.js/dist/hls.mjs'),
        },
      ],
    },
    build: {
      outDir: 'dist',
      emptyOutDir: true,
      sourcemap: false,
      target: 'es2022',
      chunkSizeWarningLimit: 650,
      rollupOptions: {
        output: {
          manualChunks: {
            hls: ['hls.js'],
            vue: ['vue'],
          },
        },
      },
    },
    server: {
      host: '127.0.0.1',
      port: 5175,
      strictPort: true,
    },
    clearScreen: false,
  }
}
