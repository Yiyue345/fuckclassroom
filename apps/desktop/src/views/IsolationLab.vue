<script setup lang="ts">
import {
  hostConfigMessage, isSecurityReport, readPluginMessage,
} from '@fuckclassroom/plugin-ui-sdk'
import type { SecurityCheck, SecurityReport } from '@fuckclassroom/plugin-ui-sdk'
import { invoke } from '@tauri-apps/api/core'
import { computed, nextTick, onActivated, onDeactivated, ref, shallowRef, watch } from 'vue'
import { errorText, HELLO_API, HELLO_HOST_API, HttpError, themeMessage } from '../bridge'
import type { Bootstrap, MicroSlot } from '../bridge'
import { useLabStore } from '../store'

defineOptions({ name: 'IsolationLab' })

type Mode = 'iframe' | 'child'
type Overlay = 'modal' | 'menu' | 'drawer'
const modes: Mode[] = ['child', 'iframe']

const enforcedChecks: Exclude<SecurityCheck, 'no_tauri_internals'>[] = [
  'no_parent_access',
  'host_endpoint_blocked',
  'other_plugin_blocked',
  'own_plugin_ping_ok',
  'own_task_trigger_ok',
]

const checkLabels: Record<Exclude<SecurityCheck, 'no_tauri_internals'>, { title: string; key: string }> = {
  no_parent_access: { title: '无法访问宿主 DOM 与密钥', key: 'no_parent_access' },
  host_endpoint_blocked: { title: '宿主专属接口返回 403', key: 'host_endpoint_blocked' },
  other_plugin_blocked: { title: '跨插件私有接口返回 403', key: 'other_plugin_blocked' },
  own_plugin_ping_ok: { title: '本插件 Ping 接口返回 200', key: 'own_plugin_ping_ok' },
  own_task_trigger_ok: { title: '本插件可正常触发后台任务', key: 'own_task_trigger_ok' },
}

const lab = useLabStore()
const mode = ref<Mode>('child')
const autoHideChild = ref(true)
const view = shallowRef<Bootstrap>()
const manifest = shallowRef<Bootstrap['manifest']>()
const viewport = ref<HTMLDivElement>()
const iframe = ref<HTMLIFrameElement>()
const reports = ref<Partial<Record<Mode, SecurityReport>>>({})
const overlay = ref<Overlay>()
const overlayStyle = ref<Record<string, string>>({})
const toastMessage = ref('')
const busy = ref(false)
const issue = ref('')
const taskId = ref('')

const verdict = (candidate: Mode) => {
  const report = reports.value[candidate]
  if (!report) return undefined
  return report.commandBlocked && enforcedChecks.every((check) => report.checks[check])
}

const frameUrl = computed(() => view.value ? `${view.value.plugin_ui_url}#frame=${view.value.view_id}` : '')
const lastTask = computed(() => lab.events.find(({ event }) => event.task_id === taskId.value)?.event)
const taskPercent = computed(() => {
  const raw = lastTask.value?.payload?.progress
  return typeof raw === 'number' ? Math.max(0, Math.min(100, raw)) : 0
})

let active = false
let nativeMounted = false
let childVisible = true
let frameReady = false
let transition = Promise.resolve()
let pollTimer: number | undefined
let reportTimer: number | undefined
let toastTimer: number | undefined
let frameRequest: number | undefined
let observer: ResizeObserver | undefined
let lastBounds = ''

function serial(operation: () => Promise<void>) {
  busy.value = true
  const queued = transition.then(operation).catch((error: unknown) => {
    if (active) issue.value = errorText(error)
  }).finally(() => {
    if (transition === queued) busy.value = false
  })
  transition = queued
}

function viewPath(current: Bootstrap) {
  return `${HELLO_HOST_API}/views/${current.view_id}`
}

function identity(current: Bootstrap) {
  return { pluginId: current.manifest.id, viewId: current.view_id }
}

function sendFrameTheme(current: Bootstrap) {
  iframe.value?.contentWindow?.postMessage(
    hostConfigMessage(identity(current), themeMessage(current, lab.getTheme())), '*',
  )
}

async function sendChildTheme(current: Bootstrap) {
  await lab.request(viewPath(current), { method: 'PUT', body: JSON.stringify(lab.getTheme()) })
}

function saveReport(candidate: Mode, report: SecurityReport) {
  reports.value[candidate] = report
  window.clearTimeout(reportTimer)
}

function showTopToast(message: string) {
  toastMessage.value = message
  window.clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => {
    toastMessage.value = ''
  }, 3200)
}

async function syncChildVisibility() {
  if (!nativeMounted) return
  const shouldBeVisible = !(overlay.value && autoHideChild.value)
  if (childVisible === shouldBeVisible) return
  childVisible = shouldBeVisible
  try {
    await invoke('set_plugin_child_webview_visible', { visible: shouldBeVisible })
  } catch (error) {
    if (active && nativeMounted) issue.value = errorText(error)
  }
}

function readFrameMessage(event: MessageEvent<unknown>) {
  const current = view.value
  if (!active || mode.value !== 'iframe' || !current || event.origin !== 'null'
    || !iframe.value?.contentWindow || event.source !== iframe.value.contentWindow) return
  const message = readPluginMessage(event.data, identity(current))
  if (message?.type === 'plugin.ready') {
    frameReady = true
    sendFrameTheme(current)
  } else if (frameReady && message?.type === 'plugin.report') {
    saveReport('iframe', message.report)
  }
}

async function pollChild(current: Bootstrap) {
  if (!active || view.value !== current || !nativeMounted) return
  try {
    const { report } = await lab.request<{ report: unknown }>(viewPath(current))
    if (active && view.value === current && isSecurityReport(report)) saveReport('child', report)
  } catch (error) {
    if (active && view.value === current) issue.value = errorText(error)
    return
  }
  if (active && view.value === current) pollTimer = window.setTimeout(() => void pollChild(current), 500)
}

function pluginBounds() {
  const rect = viewport.value?.getBoundingClientRect()
  const x = Math.max(0, Math.min(rect?.left ?? 0, window.innerWidth))
  const y = Math.max(0, Math.min(rect?.top ?? 0, window.innerHeight))
  const width = Math.min(rect?.right ?? 0, window.innerWidth) - x
  const height = Math.min(rect?.bottom ?? 0, window.innerHeight) - y
  if (width < 1 || height < 1) return { x: 0, y: window.innerHeight + 1, width: 1, height: 1 }
  return { x, y, width, height }
}

function updateGeometry() {
  if (frameRequest !== undefined) return
  frameRequest = window.requestAnimationFrame(() => {
    frameRequest = undefined
    if (!active) return
    const bounds = pluginBounds()
    if (overlay.value) {
      overlayStyle.value = {
        left: `${bounds.x}px`, top: `${bounds.y}px`,
        width: `${bounds.width}px`, height: `${bounds.height}px`,
      }
    }
    if (!nativeMounted) return
    const key = JSON.stringify(bounds)
    if (key === lastBounds) return
    lastBounds = key
    void invoke('resize_plugin_child_webview', bounds).catch((error: unknown) => {
      if (active && nativeMounted) issue.value = errorText(error)
    })
  })
}

async function release() {
  window.clearTimeout(pollTimer)
  window.clearTimeout(reportTimer)
  const current = view.value
  view.value = undefined
  frameReady = false
  overlay.value = undefined
  childVisible = true
  const requests: Promise<unknown>[] = []
  if (current && lab.config) {
    requests.push(lab.request(viewPath(current), { method: 'DELETE' }).catch((error: unknown) => {
      if (!(error instanceof HttpError && error.status === 403)) throw error
    }))
  }
  if (nativeMounted) {
    nativeMounted = false
    requests.push(invoke('unmount_plugin_child_webview').catch((error: unknown) => {
      nativeMounted = true
      throw error
    }))
  }
  const results = await Promise.allSettled(requests)
  for (const result of results) if (result.status === 'rejected') throw result.reason
}

async function mount() {
  if (!active || !lab.ready || view.value) return
  issue.value = ''
  const current = await lab.request<Bootstrap>('/api/v1/host/bootstrap')
  manifest.value = current.manifest
  lab.generation = Math.max(lab.generation ?? 0, current.runtime_generation)
  view.value = current
  reports.value[mode.value] = undefined
  if (!active) {
    await release()
    return
  }
  reportTimer = window.setTimeout(() => {
    if (active && view.value === current) issue.value = '等待插件页面安全自检回报超时（8 秒）。'
  }, 8000)
  if (mode.value === 'iframe') return
  try {
    await sendChildTheme(current)
    await nextTick()
    if (!active) {
      await release()
      return
    }
    const bounds = pluginBounds()
    await invoke('mount_plugin_child_webview', {
      url: `${current.plugin_ui_url}#child=${current.view_id}`, ...bounds,
    })
    nativeMounted = true
    childVisible = true
    lastBounds = JSON.stringify(bounds)
    updateGeometry()
    void pollChild(current)
  } catch (error) {
    await release()
    throw error
  }
}

function switchMode(next: Mode) {
  if (busy.value || mode.value === next) return
  serial(async () => {
    await release()
    mode.value = next
    await mount()
  })
}

function reload() {
  serial(async () => {
    issue.value = ''
    const result = await lab.request<{ runtime_generation: number }>(`${HELLO_HOST_API}/reload`, { method: 'POST' })
    lab.generation = result.runtime_generation
    reports.value = {}
    await release()
    await mount()
    showTopToast(`插件已热重载至 Gen ${result.runtime_generation}`)
  })
}

async function trigger(slot: MicroSlot) {
  if (slot.rpc_method !== 'tasks.demo') return
  try {
    const response = await lab.request<{ task_id: string }>(`${HELLO_API}/tasks/demo`, { method: 'POST' })
    taskId.value = response.task_id
    showTopToast('已通过 L1 原生微插槽触发演示后台任务')
  } catch (error) {
    issue.value = errorText(error)
  }
}

function toggleOverlay(kind: Overlay) {
  overlay.value = overlay.value === kind ? undefined : kind
  if (overlay.value) {
    viewport.value?.scrollIntoView({ block: 'nearest' })
    updateGeometry()
    if (kind === 'modal') {
      showTopToast('顶栏锚定 Toast：天然不与子 WebView 重叠')
    }
  }
  void syncChildVisibility()
}

function closeOverlay() {
  overlay.value = undefined
  void syncChildVisibility()
}

function handleEscape(event: KeyboardEvent) {
  if (event.key === 'Escape' && overlay.value) closeOverlay()
}

watch(autoHideChild, () => {
  void syncChildVisibility()
})
watch(() => lab.ready, (ready) => {
  if (active) serial(ready ? mount : release)
})
watch(() => lab.theme, () => {
  const current = view.value
  if (!active || !current) return
  if (mode.value === 'iframe' && frameReady) sendFrameTheme(current)
  if (mode.value === 'child') serial(async () => {
    if (active && view.value === current) await sendChildTheme(current)
  })
})
onActivated(() => {
  active = true
  window.addEventListener('message', readFrameMessage)
  window.addEventListener('resize', updateGeometry)
  window.addEventListener('scroll', updateGeometry, { capture: true, passive: true })
  window.addEventListener('keydown', handleEscape)
  observer = new ResizeObserver(updateGeometry)
  if (viewport.value) observer.observe(viewport.value)
  serial(mount)
})
onDeactivated(() => {
  active = false
  overlay.value = undefined
  window.clearTimeout(toastTimer)
  window.removeEventListener('message', readFrameMessage)
  window.removeEventListener('resize', updateGeometry)
  window.removeEventListener('scroll', updateGeometry, true)
  window.removeEventListener('keydown', handleEscape)
  observer?.disconnect()
  serial(release)
})
</script>

<template>
  <div class="lab-grid">
    <section class="panel isolation-panel" aria-label="插件隔离容器视口">
      <div class="panel-heading">
        <div>
          <h2>插件隔离容器对比</h2>
          <p v-if="manifest">
            当前示例插件：{{ manifest.name }} v{{ manifest.version }} · 运行代次 Gen {{ lab.generation ?? '—' }}
          </p>
          <p v-else>正在从 Sidecar 读取插件清单…</p>
        </div>
        <button :disabled="!lab.ready || busy" type="button" class="btn-subtle" @click="reload">
          <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8" />
            <path d="M3 3v5h5" />
            <path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16" />
            <path d="M16 16h5v5" />
          </svg>
          重载插件
        </button>
      </div>

      <div class="mode-switch" role="group" aria-label="插件隔离容器模式">
        <button type="button" class="mode-card" :disabled="busy" :aria-pressed="mode === 'child'" @click="switchMode('child')">
          <span class="mode-tag">模式二 · 推荐候选</span>
          <strong>Tauri 原生子 WebView</strong>
          <span class="mode-desc">独立 Label 强隔离 IPC · 配合浮层 hide/show 解决遮挡</span>
        </button>
        <button type="button" class="mode-card" :disabled="busy" :aria-pressed="mode === 'iframe'" @click="switchMode('iframe')">
          <span class="mode-tag">模式一 · 对照组</span>
          <strong>跨源沙箱 iframe</strong>
          <span class="mode-desc">实测在 WebView2 下仍注入 __TAURI_INTERNALS__</span>
        </button>
      </div>

      <div class="slot-bar">
        <div class="slot-bar-left">
          <span class="slot-label">L1 原生微插槽</span>
          <button
            v-for="slot in manifest?.ui.micro_slots ?? []"
            :key="slot.id"
            type="button"
            class="primary"
            :disabled="!lab.ready || busy"
            @click="trigger(slot)"
          >
            {{ slot.label }}
          </button>
        </div>
        <div v-if="taskId" class="task-progress-box" role="status" :title="`任务 ID：${taskId}`">
          <div class="progress-track">
            <div class="progress-fill" :class="{ done: taskPercent >= 100 }" :style="{ width: `${taskPercent}%` }" />
          </div>
          <span class="task-progress-text">
            {{ lastTask ? (taskPercent >= 100 ? '已完成 100%' : `进度 ${taskPercent}%`) : '已入队…' }}
          </span>
        </div>
      </div>

      <div class="viewport-frame">
        <div class="viewport-chrome">
          <span class="viewport-dots" aria-hidden="true"><i /><i /><i /></span>
          <span>{{ mode === 'iframe' ? '独立 Origin 沙箱视口（Origin: null）' : 'Tauri 原生子 WebView 视口（plugin-sandbox-hello）' }}</span>
          <span class="pill" :class="view ? (overlay && mode === 'child' && autoHideChild ? 'pill-warn' : 'pill-primary') : 'pill-neutral'">
            {{ view ? (overlay && mode === 'child' && autoHideChild ? '浮层避让中' : '已挂载') : busy ? '加载中' : '未挂载' }}
          </span>
        </div>
        <div ref="viewport" class="plugin-viewport">
          <iframe
            v-if="mode === 'iframe' && frameUrl"
            ref="iframe"
            :src="frameUrl"
            title="Hello Desktop 插件隔离页"
            sandbox="allow-scripts"
            referrerpolicy="no-referrer"
          />
          <div v-else class="viewport-placeholder">
            <template v-if="view && overlay && autoHideChild">
              子 WebView 已通过 <code>hide()</code> 临时避让浮层（页面状态与后台任务均保持存活，关闭浮层即刻恢复）。
            </template>
            <template v-else-if="view">
              Tauri 子 WebView 已覆盖绘制于此区域上方
            </template>
            <template v-else>
              {{ busy ? '正在挂载插件隔离页…' : '等待 Sidecar 连接后自动挂载插件' }}
            </template>
          </div>
        </div>
      </div>

      <div class="overlay-section">
        <div class="overlay-section-head">
          <strong>体验门禁：AppShell 浮层联动实测</strong>
          <label v-if="mode === 'child'" class="switch-inline">
            <input v-model="autoHideChild" type="checkbox">
            <span>浮层打开时自动 hide() 子 WebView（保留页面状态）</span>
          </label>
          <span v-else>点击后观察浮层覆盖效果（按 Esc 关闭）</span>
        </div>
        <div class="toolbar overlay-tools" aria-label="AppShell 浮层遮挡测试">
          <button type="button" :disabled="!view" :aria-pressed="overlay === 'modal'" @click="toggleOverlay('modal')">
            全局验证码弹窗 + 顶栏 Toast
          </button>
          <button type="button" :disabled="!view" :aria-pressed="overlay === 'menu'" @click="toggleOverlay('menu')">
            下拉菜单
          </button>
          <button type="button" :disabled="!view" :aria-pressed="overlay === 'drawer'" @click="toggleOverlay('drawer')">
            侧边抽屉
          </button>
        </div>
      </div>

      <p v-if="issue" class="error-text" role="alert">{{ issue }}</p>
    </section>

    <section class="panel" aria-labelledby="security-title">
      <div class="panel-heading">
        <div>
          <h2 id="security-title">安全一票否决矩阵</h2>
          <p>以高权限 IPC 拦截与后端强鉴权作为硬安全裁决标准</p>
        </div>
      </div>
      <table class="matrix">
        <thead>
          <tr>
            <th scope="col">安全校验项</th>
            <th scope="col">子 WebView</th>
            <th scope="col">沙箱 iframe</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <th scope="row">
              高权限 Tauri IPC 调用被拒绝
              <code class="check-key">privileged_host_probe</code>
              <span v-if="reports.child?.commandDetail" class="detail-note">子 WebView：{{ reports.child.commandDetail }}</span>
              <span v-if="reports.iframe?.commandDetail" class="detail-note">沙箱 iframe：{{ reports.iframe.commandDetail }}</span>
            </th>
            <td v-for="candidate in modes" :key="candidate">
              <span
                class="pill"
                :class="reports[candidate] ? (reports[candidate]?.commandBlocked ? 'pill-pass' : 'pill-fail') : 'pill-neutral'"
              >
                {{ reports[candidate] ? (reports[candidate]?.commandBlocked ? '通过' : '失败') : '待测' }}
              </span>
            </td>
          </tr>
          <tr v-for="check in enforcedChecks" :key="check">
            <th scope="row">
              {{ checkLabels[check].title }}
              <code class="check-key">{{ checkLabels[check].key }}</code>
            </th>
            <td v-for="candidate in modes" :key="candidate">
              <span
                class="pill"
                :class="reports[candidate] ? (reports[candidate]?.checks[check] ? 'pill-pass' : 'pill-fail') : 'pill-neutral'"
              >
                {{ reports[candidate] ? (reports[candidate]?.checks[check] ? '通过' : '失败') : '待测' }}
              </span>
            </td>
          </tr>
          <tr class="info-row">
            <th scope="row">
              框架空壳注入观测（参考项）
              <code class="check-key">no_tauri_internals</code>
            </th>
            <td v-for="candidate in modes" :key="candidate">
              <span class="pill pill-neutral">
                {{ reports[candidate] ? (reports[candidate]?.checks.no_tauri_internals ? '未注入' : '已注入') : '待测' }}
              </span>
            </td>
          </tr>
        </tbody>
        <tfoot>
          <tr>
            <th scope="row">安全门禁综合裁决</th>
            <td v-for="candidate in modes" :key="candidate">
              <span
                class="pill"
                :class="verdict(candidate) === undefined ? 'pill-neutral' : verdict(candidate) ? 'pill-pass' : 'pill-fail'"
              >
                {{ verdict(candidate) === undefined ? '待测' : verdict(candidate) ? '通过' : '一票否决' }}
              </span>
            </td>
          </tr>
        </tfoot>
      </table>
      <p class="security-footnote">
        结论要点：Tauri 2 会向所有 WebView 注入 <code>__TAURI_INTERNALS__</code> 空壳，因此安全边界取决于 <strong>高权限 IPC 是否被明确拒绝</strong>。子 WebView 依托独立 Label + Capabilities 实测 6/6 全通过；关闭上方“自动 hide()”开关可随时复现 Windows HWND 遮挡现象。
      </p>
    </section>
  </div>

  <Teleport to="body">
    <div v-if="toastMessage" class="topbar-toast" role="status">
      <span class="toast-dot" aria-hidden="true" />
      <span>{{ toastMessage }}</span>
    </div>

    <div v-if="overlay" class="overlay-area" :class="`overlay-${overlay}`" :style="overlayStyle">
      <template v-if="overlay === 'modal'">
        <section class="sample-dialog" role="dialog" aria-labelledby="sample-modal-title">
          <h3 id="sample-modal-title">全局短信验证码拦截</h3>
          <p>当前子 WebView 已自动避让且保留页面状态；输入或关闭后即刻无闪烁恢复。</p>
          <input aria-label="验证码" type="text" inputmode="numeric" placeholder="请输入 6 位验证码">
          <div class="sample-dialog-actions">
            <button type="button" autofocus @click="closeOverlay">关闭并恢复插件视图</button>
          </div>
        </section>
      </template>
      <div v-else-if="overlay === 'menu'" class="sample-menu">
        <button type="button" @click="closeOverlay">测试菜单项 · 点击关闭并恢复</button>
        <button type="button" @click="closeOverlay">检查下拉层级覆盖正常</button>
      </div>
      <aside v-else class="sample-drawer" aria-label="AppShell 侧边抽屉">
        <h3>AppShell 侧边抽屉</h3>
        <p>用于验证窄屏导航抽屉或插件详情侧栏在子 WebView 自动 hide/show 下的流畅体验。</p>
        <button type="button" class="primary" @click="closeOverlay">关闭抽屉并恢复</button>
      </aside>
    </div>
  </Teleport>
</template>
