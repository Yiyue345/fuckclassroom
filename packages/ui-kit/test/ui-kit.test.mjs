import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync, realpathSync, rmSync } from 'node:fs'
import { registerHooks } from 'node:module'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import test from 'node:test'
import { fileURLToPath, pathToFileURL } from 'node:url'

const testDir = dirname(fileURLToPath(import.meta.url))
const packageRoot = resolve(testDir, '..')

// Allow running `node --test` inside the monorepo even before pnpm links local node_modules/vue.
const desktopVueEntry = resolve(packageRoot, '../../apps/desktop/node_modules/vue/index.mjs')
const desktopSsrEntry = resolve(
  packageRoot,
  '../../apps/desktop/node_modules/vue/server-renderer/index.mjs',
)

registerHooks({
  resolve(specifier, context, nextResolve) {
    try {
      return nextResolve(specifier, context)
    } catch (error) {
      if (specifier === 'vue' && existsSync(desktopVueEntry)) {
        return { url: pathToFileURL(realpathSync(desktopVueEntry)).href, shortCircuit: true }
      }
      if (specifier === 'vue/server-renderer' && existsSync(desktopSsrEntry)) {
        return { url: pathToFileURL(realpathSync(desktopSsrEntry)).href, shortCircuit: true }
      }
      throw error
    }
  },
})

const uiKit = await import(pathToFileURL(resolve(packageRoot, 'dist/index.js')).href)
const vue = await import('vue')
const { renderToString } = await import('vue/server-renderer')

const EXPECTED_THEME_TOKENS = [
  '--bg',
  '--surface',
  '--surface-subtle',
  '--surface-hover',
  '--text',
  '--text-soft',
  '--text-muted',
  '--border',
  '--border-strong',
  '--primary',
  '--primary-on',
  '--primary-soft',
  '--primary-hover',
  '--green',
  '--green-soft',
  '--amber',
  '--amber-soft',
  '--red',
  '--red-soft',
]

const EXPECTED_COMPONENTS = [
  'FcExpander',
  'FcButton',
  'FcBadge',
  'FcCard',
  'FcBanner',
  'FcStatCard',
  'FcProgressBar',
  'FcEmptyState',
  'FcTabs',
  'FcSwitch',
  'FcSearchInput',
  'FcModal',
  'FcDataTable',
]

test('exports all 13 components, virtual scroll helper, and plugin installer', () => {
  for (const name of EXPECTED_COMPONENTS) {
    const comp = uiKit[name]
    assert.ok(comp, `Expected export ${name} to exist`)
    assert.equal(comp.name, name)
    assert.equal(typeof comp.setup, 'function', `${name} should define setup()`)
  }
  assert.equal(typeof uiKit.computeVirtualWindow, 'function')
  assert.equal(typeof uiKit.FcUiKit?.install, 'function')
  assert.deepEqual([...uiKit.THEME_TOKEN_NAMES], EXPECTED_THEME_TOKENS)
})

test('CSS tokens include all 19 THEME_TOKENS in light/dark/@property and zero external CDNs', () => {
  const tokensCss = readFileSync(resolve(packageRoot, 'dist/styles/tokens.css'), 'utf8')
  const componentsCss = readFileSync(resolve(packageRoot, 'dist/styles/components.css'), 'utf8')

  const rootBlockMatch = tokensCss.match(/:root\s*\{([\s\S]*?)\}/)
  const darkBlockMatch = tokensCss.match(/html\[data-theme="dark"\]\s*\{([\s\S]*?)\}/)
  assert.ok(rootBlockMatch, 'tokens.css must define :root block')
  assert.ok(darkBlockMatch, 'tokens.css must define html[data-theme="dark"] block')

  const rootBlock = rootBlockMatch[1]
  const darkBlock = darkBlockMatch[1]

  for (const token of EXPECTED_THEME_TOKENS) {
    assert.match(
      tokensCss,
      new RegExp(`@property\\s+${token}\\b`),
      `Missing @property registration for ${token}`,
    )
    assert.match(rootBlock, new RegExp(`${token}\\s*:`), `Missing :root definition for ${token}`)
    assert.match(
      darkBlock,
      new RegExp(`${token}\\s*:`),
      `Missing dark theme definition for ${token}`,
    )
  }

  assert.match(tokensCss, /prefers-reduced-motion:\s*reduce/)
  assert.match(componentsCss, /prefers-reduced-motion:\s*reduce/)
  assert.doesNotMatch(tokensCss, /https?:\/\//i, 'tokens.css must not reference external CDNs')
  assert.doesNotMatch(
    componentsCss,
    /https?:\/\//i,
    'components.css must not reference external CDNs',
  )
})

test('computeVirtualWindow accurately handles 0, 50, and 5,200 rows', () => {
  // 0 rows
  const empty = uiKit.computeVirtualWindow({
    totalCount: 0,
    rowHeight: 44,
    viewportHeight: 520,
    scrollTop: 0,
  })
  assert.deepEqual(empty, {
    startIndex: 0,
    endIndex: 0,
    offsetTop: 0,
    offsetBottom: 0,
    totalHeight: 0,
    visibleCount: 0,
  })

  // 50 rows at top
  const mediumTop = uiKit.computeVirtualWindow({
    totalCount: 50,
    rowHeight: 44,
    viewportHeight: 520,
    scrollTop: 0,
    overscan: 6,
  })
  assert.equal(mediumTop.startIndex, 0)
  assert.equal(mediumTop.endIndex, 18) // ceil(520/44)=12 + 6
  assert.equal(mediumTop.totalHeight, 50 * 44)
  assert.equal(
    mediumTop.offsetTop + mediumTop.visibleCount * 44 + mediumTop.offsetBottom,
    mediumTop.totalHeight,
  )

  // 50 rows near bottom
  const mediumBottom = uiKit.computeVirtualWindow({
    totalCount: 50,
    rowHeight: 44,
    viewportHeight: 520,
    scrollTop: 99999,
    overscan: 6,
  })
  assert.equal(mediumBottom.endIndex, 50)
  assert.equal(mediumBottom.offsetBottom, 0)
  assert.equal(
    mediumBottom.offsetTop + mediumBottom.visibleCount * 44 + mediumBottom.offsetBottom,
    50 * 44,
  )

  // 5,200 rows at top, middle, and bottom
  const largeTop = uiKit.computeVirtualWindow({
    totalCount: 5200,
    rowHeight: 44,
    viewportHeight: 520,
    scrollTop: 0,
    overscan: 6,
  })
  assert.equal(largeTop.startIndex, 0)
  assert.equal(largeTop.endIndex, 18)
  assert.equal(largeTop.totalHeight, 5200 * 44)
  assert.ok(largeTop.visibleCount <= 25)

  const largeMid = uiKit.computeVirtualWindow({
    totalCount: 5200,
    rowHeight: 44,
    viewportHeight: 520,
    scrollTop: 2600 * 44,
    overscan: 6,
  })
  assert.equal(largeMid.startIndex, 2594)
  assert.equal(largeMid.endIndex, 2618)
  assert.equal(largeMid.visibleCount, 24)
  assert.equal(
    largeMid.offsetTop + largeMid.visibleCount * 44 + largeMid.offsetBottom,
    5200 * 44,
  )

  const largeBottom = uiKit.computeVirtualWindow({
    totalCount: 5200,
    rowHeight: 44,
    viewportHeight: 520,
    scrollTop: 5200 * 44,
    overscan: 6,
  })
  assert.equal(largeBottom.endIndex, 5200)
  assert.equal(largeBottom.offsetBottom, 0)
  assert.ok(largeBottom.startIndex >= 5180)
  assert.equal(
    largeBottom.offsetTop + largeBottom.visibleCount * 44 + largeBottom.offsetBottom,
    5200 * 44,
  )
})

test('SSR renders core components and virtualizes 5,200 rows in FcDataTable', async () => {
  const rows = Array.from({ length: 5200 }, (_, i) => ({
    id: `course-${i + 1}`,
    code: `CS${1000 + i}`,
    title: `高等软件工程 ${i + 1}`,
    credits: 3,
  }))

  const columns = [
    { key: 'code', label: '课程号', width: 110, numeric: true },
    { key: 'title', label: '课程名称', sortable: true },
    { key: 'credits', label: '学分', width: 80, align: 'right', numeric: true },
  ]

  const app = vue.createSSRApp({
    render() {
      return vue.h('div', [
        vue.h(uiKit.FcButton, { variant: 'primary', loading: true }, () => '同步课程'),
        vue.h(uiKit.FcBadge, { tone: 'success', dot: true }, () => '运行中'),
        vue.h(
          uiKit.FcCard,
          { title: '课程总览', subtitle: '支持 5,200 门课程高速检索' },
          {
            default: () =>
              vue.h(uiKit.FcStatCard, {
                label: '已同步课程',
                value: 5200,
                hint: '全部启用虚拟滚动',
                tone: 'primary',
              }),
          },
        ),
        vue.h(uiKit.FcBanner, { tone: 'warning', title: '会话提示', dismissible: true }, () => '请重新认证'),
        vue.h(uiKit.FcProgressBar, { value: 64, label: '下载进度', showPercent: true }),
        vue.h(uiKit.FcEmptyState, { title: '暂无记录', description: '请先执行一次同步' }),
        vue.h(uiKit.FcTabs, {
          modelValue: 'courses',
          items: [
            { id: 'courses', label: '课程列表', badge: 5200 },
            { id: 'tasks', label: '任务队列', badge: 2 },
          ],
        }),
        vue.h(uiKit.FcSwitch, { modelValue: true, label: '自动刷新' }),
        vue.h(uiKit.FcSearchInput, { modelValue: '软件工程', placeholder: '搜索课程' }),
        vue.h(
          uiKit.FcModal,
          { open: true, title: '导出设置', teleportTo: false },
          { default: () => '确认导出当前课程清单' },
        ),
        vue.h(uiKit.FcDataTable, {
          columns,
          rows,
          rowHeight: 44,
          maxHeight: 520,
          virtual: true,
          sortKey: 'title',
          sortDir: 'asc',
        }),
      ])
    },
  })

  const html = await renderToString(app)

  assert.match(html, /class="fc-btn fc-btn--primary fc-btn--md fc-btn--loading"/)
  assert.match(html, /role="switch"[^>]*aria-checked="true"/)
  assert.match(html, /role="tablist"/)
  assert.match(html, /role="dialog"[^>]*aria-modal="true"/)
  assert.match(html, /data-virtual="true"[^>]*data-total-rows="5200"[^>]*data-rendered-rows="18"/)
  assert.match(html, /高等软件工程 1<\/td>/)
  assert.doesNotMatch(html, /高等软件工程 5200<\/td>/)
})

test('npm pack --dry-run contains only clean dist/, README.md, and package.json', () => {
  const cacheDir = mkdtempSync(join(tmpdir(), 'fc-ui-kit-npm-cache-'))
  try {
    const args = ['pack', '--dry-run', '--json', '--ignore-scripts', '--cache', cacheDir]
    const stdout =
      process.platform === 'win32'
        ? execFileSync('cmd.exe', ['/d', '/s', '/c', 'npm', ...args], {
            cwd: packageRoot,
            encoding: 'utf8',
          })
        : execFileSync('npm', args, {
            cwd: packageRoot,
            encoding: 'utf8',
          })

    const parsed = JSON.parse(stdout)
    const packEntry = Array.isArray(parsed)
      ? parsed[0]
      : parsed?.['@fuckclassroom/ui-kit'] ?? Object.values(parsed ?? {})[0]
    assert.ok(packEntry && Array.isArray(packEntry.files), 'Expected npm pack file listing')
    const files = packEntry.files.map((entry) => entry.path).sort()

    assert.ok(files.includes('package.json'))
    assert.ok(files.includes('README.md'))
    assert.ok(files.includes('dist/index.js'))
    assert.ok(files.includes('dist/index.d.ts'))
    assert.ok(files.includes('dist/styles/tokens.css'))
    assert.ok(files.includes('dist/styles/components.css'))

    for (const filePath of files) {
      const allowed =
        filePath === 'package.json' || filePath === 'README.md' || filePath.startsWith('dist/')
      assert.ok(allowed, `Unexpected file included in npm pack: ${filePath}`)
    }
  } finally {
    rmSync(cacheDir, { recursive: true, force: true })
  }
})

test('undo cancels a pending submission, including when the view closes', async (t) => {
  t.mock.timers.enable({ apis: ['setInterval'] })
  const renderer = vue.createRenderer({
    createElement: () => ({}), insert() {}, remove() {}, patchProp() {}, setElementText() {},
  })
  let pending
  const app = renderer.createApp({
    setup() {
      pending = uiKit.usePendingSubmit()
      return () => vue.h('div')
    },
  })
  app.mount({})
  const first = pending.waitForSubmit()
  assert.equal(await pending.waitForSubmit(), false)
  t.mock.timers.tick(1000)
  assert.equal(pending.remaining.value, 2)
  pending.undo()
  assert.equal(await first, false)
  const next = pending.waitForSubmit()
  for (let i = 0; i < 3; i++) t.mock.timers.tick(1000)
  assert.equal(await next, true)
  const last = pending.waitForSubmit()
  app.unmount()
  assert.equal(await last, false)
})
