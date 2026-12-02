import { spawnSync } from 'node:child_process'
import { copyFileSync, existsSync, mkdirSync, rmSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const packageRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const distDir = resolve(packageRoot, 'dist')

function resolveTscBin() {
  const candidates = [
    resolve(packageRoot, 'node_modules/typescript/bin/tsc'),
    resolve(packageRoot, '../../node_modules/typescript/bin/tsc'),
    resolve(packageRoot, '../../apps/desktop/node_modules/typescript/bin/tsc'),
    resolve(packageRoot, '../plugin-ui-sdk/node_modules/typescript/bin/tsc'),
  ]
  for (const candidate of candidates) {
    if (existsSync(candidate)) return candidate
  }
  throw new Error('Could not locate TypeScript compiler (typescript/bin/tsc).')
}

rmSync(distDir, { recursive: true, force: true })

const tscBin = resolveTscBin()
const result = spawnSync(process.execPath, [tscBin, '-p', resolve(packageRoot, 'tsconfig.json')], {
  cwd: packageRoot,
  stdio: 'inherit',
})

if (result.status !== 0) {
  process.exit(result.status ?? 1)
}

const stylesSrcDir = resolve(packageRoot, 'src/styles')
const stylesDistDir = resolve(distDir, 'styles')
mkdirSync(stylesDistDir, { recursive: true })

for (const filename of ['tokens.css', 'components.css']) {
  copyFileSync(resolve(stylesSrcDir, filename), resolve(stylesDistDir, filename))
}
