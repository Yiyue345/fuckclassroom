<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import type { PluginViewBounds, PopupMenuItem } from '../bridge'
import MicroSlotBar from '../components/MicroSlotBar.vue'
import { usePluginHostStore } from '../stores/pluginHost'
import { usePluginsStore } from '../stores/plugins'
import { useRuntimeStore } from '../stores/runtime'
import { useUpdaterStore } from '../stores/updater'

const route = useRoute()
const router = useRouter()
const runtime = useRuntimeStore()
const pluginHost = usePluginHostStore()
const pluginsStore = usePluginsStore()
const updater = useUpdaterStore()

const viewportRef = ref<HTMLDivElement | null>(null)
const userClosed = ref(false)
const reloadNonce = ref(0)

let resizeObserver: ResizeObserver | undefined
let rafId: number | undefined
let lastBoundsKey = ''
let isMountedOnHost = false
let lastMountedSignature = ''

const pluginId = computed(() => String(route.params.pluginId ?? '').trim())

const pageInfo = computed(() => pluginHost.getPage(pluginId.value))
const viewSnapshot = computed(() => pluginHost.getViewSnapshot(pluginId.value))
const activeSession = computed(() => pluginHost.sessionsByPlugin[pluginId.value])

const pluginMeta = computed(() =>
  pluginsStore.plugins.find((item) => item.id === pluginId.value),
)

const navMeta = computed(() =>
  pluginHost.navItems.find((item) => item.plugin_id === pluginId.value),
)

const displayName = computed(
  () => pluginMeta.value?.name || navMeta.value?.label || pluginId.value || '插件视图',
)

const isCurrentMounted = computed(
  () =>
    !userClosed.value &&
    Boolean(viewSnapshot.value) &&
    pluginHost.poolSnapshot.activePluginId === pluginId.value,
)

const isMounting = computed(() => pluginHost.mountingPluginId === pluginId.value)

const currentKeepAlive = computed(() => {
  if (viewSnapshot.value) return viewSnapshot.value.keepAlive
  if (activeSession.value) return activeSession.value.keepAlive
  return Boolean(pageInfo.value?.keep_alive)
})

const statusPill = computed(() => {
  if (isMounting.value) return { label: '加载中…', tone: 'tone-primary' }
  if (pluginHost.mountError) return { label: '挂载失败', tone: 'tone-red' }
  if (userClosed.value) return { label: '已关闭', tone: 'tone-neutral' }
  if (!pageInfo.value && pluginHost.loaded) return { label: '无桌面页面', tone: 'tone-amber' }
  if (isCurrentMounted.value && runtime.overlayDepth > 0) {
    return { label: '浮层避让中', tone: 'tone-amber' }
  }
  if (isCurrentMounted.value) {
    return currentKeepAlive.value
      ? { label: '已挂载 · 保活', tone: 'tone-green' }
      : { label: '已挂载', tone: 'tone-green' }
  }
  return { label: '等待挂载', tone: 'tone-neutral' }
})

function measureBounds(): PluginViewBounds | null {
  const el = viewportRef.value
  if (!el) return null
  const rect = el.getBoundingClientRect()
  const x = Math.max(0, Math.min(rect.left, window.innerWidth))
  const y = Math.max(0, Math.min(rect.top, window.innerHeight))
  const width = Math.min(rect.right, window.innerWidth) - x
  const height = Math.min(rect.bottom, window.innerHeight) - y
  if (width < 2 || height < 2) return null
  return {
    x: Math.round(x),
    y: Math.round(y),
    width: Math.round(width),
    height: Math.round(height),
  }
}

function scheduleResize(force = false) {
  if (!isMountedOnHost || userClosed.value) return
  if (rafId !== undefined) return
  rafId = window.requestAnimationFrame(() => {
    rafId = undefined
    if (!isMountedOnHost || userClosed.value || !isCurrentMounted.value) return
    const bounds = measureBounds()
    if (!bounds) return
    const key = `${bounds.x},${bounds.y},${bounds.width},${bounds.height}`
    if (!force && key === lastBoundsKey) return
    lastBoundsKey = key
    void pluginHost.resizeActive(bounds)
  })
}

async function ensureMounted(options?: { forceReload?: boolean }) {
  const id = pluginId.value
  if (!isMountedOnHost || !id || !runtime.ready || !runtime.isDesktopBackend) return
  if (userClosed.value && !options?.forceReload) return

  if (!pluginHost.loaded && !pluginHost.loadingExtensions) {
    await pluginHost.fetchExtensions()
  }
  if (!isMountedOnHost || pluginId.value !== id) return
  if (!pluginHost.hasPage(id)) return

  const search = new URLSearchParams()
  for (const key of ['tab', 'course_id', 'lesson_id']) {
    const value = route.query[key]
    if (typeof value === 'string' && /^[a-zA-Z0-9_.-]{1,128}$/.test(value)) search.set(key, value)
  }
  const signature = `${search}:${id}:${runtime.generation ?? 0}:${reloadNonce.value}`
  if (!options?.forceReload && signature === lastMountedSignature && isCurrentMounted.value) {
    scheduleResize(true)
    return
  }

  await nextTick()
  const bounds = measureBounds()
  if (!bounds) return

  userClosed.value = false
  lastBoundsKey = `${bounds.x},${bounds.y},${bounds.width},${bounds.height}`
  lastMountedSignature = signature

  await runtime.setPluginHostActive(true)
  if (!isMountedOnHost || pluginId.value !== id) return

  await pluginHost.openPluginPage(id, bounds, {
    forceReload: options?.forceReload,
    search: search.toString(),
  })
  if (isMountedOnHost && pluginId.value === id) {
    scheduleResize(true)
  }
}

async function reloadView() {
  userClosed.value = false
  reloadNonce.value += 1
  await ensureMounted({ forceReload: true })
}

async function handleKeepAliveToggle(event: Event) {
  const next = (event.target as HTMLInputElement).checked
  if (!pluginId.value) return
  if (viewSnapshot.value) {
    await pluginHost.toggleKeepAlive(pluginId.value, next)
  }
}

async function closeCurrentView() {
  if (!pluginId.value) return
  userClosed.value = true
  lastMountedSignature = ''
  await pluginHost.closePluginView(pluginId.value)
}

async function openMoreMenu(event: MouseEvent) {
  const target = event.currentTarget as HTMLElement | null
  const rect = target?.getBoundingClientRect()
  const position = rect
    ? { x: Math.round(rect.left), y: Math.round(rect.bottom + 4) }
    : undefined

  const items: PopupMenuItem[] = [
    {
      id: 'reload',
      label: '强制刷新插件界面',
      enabled: Boolean(pageInfo.value) && runtime.ready,
    },
    {
      id: 'keep_alive',
      label: '后台保持运行（保活）',
      enabled: Boolean(viewSnapshot.value),
      checked: currentKeepAlive.value,
    },
    { id: '', label: '', separator: true },
    { id: 'go_plugins', label: '前往插件与市场' },
    { id: 'go_settings', label: '打开通用设置' },
    { id: 'go_tasks', label: '查看任务中心' },
    { id: '', label: '', separator: true },
    {
      id: 'close_current',
      label: '关闭当前插件视图',
      enabled: Boolean(viewSnapshot.value),
    },
    {
      id: 'close_all',
      label: `关闭全部缓存视图 (${pluginHost.cachedCount})`,
      enabled: pluginHost.cachedCount > 0,
    },
  ]

  const selected = await runtime.showNativePopupMenu(items, position)
  if (!selected) return

  if (selected === 'reload') {
    void reloadView()
  } else if (selected === 'keep_alive' && pluginId.value && viewSnapshot.value) {
    void pluginHost.toggleKeepAlive(pluginId.value, !currentKeepAlive.value)
  } else if (selected === 'go_plugins') {
    void router.push('/plugins')
  } else if (selected === 'go_settings') {
    void router.push('/settings')
  } else if (selected === 'go_tasks') {
    void router.push('/tasks')
  } else if (selected === 'close_current') {
    void closeCurrentView()
  } else if (selected === 'close_all') {
    userClosed.value = true
    lastMountedSignature = ''
    void pluginHost.closeAllViews()
  }
}

watch(
  () => route.fullPath,
  () => {
    userClosed.value = false
    lastMountedSignature = ''
    lastBoundsKey = ''
    void ensureMounted()
  },
)

watch(
  () => [runtime.ready, pluginHost.loaded, runtime.generation, Boolean(pageInfo.value)] as const,
  ([isReady, isLoaded, , hasPluginPage]) => {
    if (isReady && isLoaded && hasPluginPage && !userClosed.value) {
      void ensureMounted()
    }
  },
)

watch(
  () => [pluginsStore.sidecarRestartRequired, updater.showTopBanner] as const,
  () => {
    void nextTick(() => scheduleResize(true))
  },
)

function handleWindowResize() {
  scheduleResize(false)
}

onBeforeRouteLeave((to) => {
  if (!to.path.startsWith('/plugin/')) {
    isMountedOnHost = false
    void runtime.setPluginHostActive(false)
  }
})

onMounted(() => {
  isMountedOnHost = true
  window.addEventListener('resize', handleWindowResize)
  resizeObserver = new ResizeObserver(() => scheduleResize(false))
  if (viewportRef.value) {
    resizeObserver.observe(viewportRef.value)
  }
  void runtime.setPluginHostActive(true).then(() => ensureMounted())
})

onBeforeUnmount(() => {
  isMountedOnHost = false
  window.removeEventListener('resize', handleWindowResize)
  if (rafId !== undefined) {
    window.cancelAnimationFrame(rafId)
    rafId = undefined
  }
  resizeObserver?.disconnect()
  resizeObserver = undefined
  void runtime.setPluginHostActive(false)
})
</script>

<template>
  <div class="plugin-host-page">
    <div class="plugin-host-toolbar" role="toolbar" aria-label="插件视图控制栏">
      <div class="plugin-host-toolbar-left">
        <strong class="plugin-host-title">{{ displayName }}</strong>
        <code class="plugin-id">{{ pluginId }}</code>
        <span class="status-pill" :class="statusPill.tone">
          <span v-if="isMounting" class="pulse-dot" aria-hidden="true" />
          {{ statusPill.label }}
        </span>
        <span
          v-if="pluginHost.cachedCount > 0"
          class="plugin-host-cache-meta"
          :title="`当前已缓存 ${pluginHost.cachedCount} / ${pluginHost.poolSnapshot.maxCached} 个插件视图`"
        >
          缓存 {{ pluginHost.cachedCount }}/{{ pluginHost.poolSnapshot.maxCached }}
        </span>

        <MicroSlotBar
          v-if="pluginId"
          :slot-name="`plugin.${pluginId}.toolbar`"
          :context-params="{ plugin_id: pluginId }"
          compact
        />
      </div>

      <div class="plugin-host-toolbar-right">
        <label
          class="plugin-keepalive-toggle"
          title="开启保活后，切换至其他页面时该插件视图继续保留在缓存池中（适合视频播放、定时选课或未保存表单）"
        >
          <span class="plugin-keepalive-label">后台保活</span>
          <span class="switch">
            <input
              type="checkbox"
              :checked="currentKeepAlive"
              :disabled="!viewSnapshot || isMounting"
              @change="handleKeepAliveToggle"
            >
            <span class="switch-track" aria-hidden="true" />
          </span>
        </label>

        <button
          type="button"
          class="btn-subtle btn-compact"
          :disabled="!runtime.ready || !pageInfo || isMounting"
          @click="reloadView"
        >
          {{ isMounting ? '加载中…' : '刷新视图' }}
        </button>

        <button
          type="button"
          class="btn-subtle btn-compact"
          @click="openMoreMenu"
        >
          更多操作 ▾
        </button>

        <button
          v-if="viewSnapshot"
          type="button"
          class="btn-ghost btn-compact"
          title="关闭并释放该插件子 WebView 内存"
          @click="closeCurrentView"
        >
          关闭视图
        </button>
      </div>
    </div>

    <div ref="viewportRef" class="plugin-host-viewport">
      <div class="plugin-host-placeholder">
        <template v-if="pluginHost.mountError">
          <div class="plugin-host-state-card is-error">
            <h3>无法挂载插件界面</h3>
            <p>{{ pluginHost.mountError }}</p>
            <div class="action-btns">
              <button type="button" class="primary btn-compact" @click="reloadView">
                重试加载
              </button>
              <button type="button" class="btn-subtle btn-compact" @click="router.push('/plugins')">
                前往插件管理
              </button>
            </div>
          </div>
        </template>

        <template v-else-if="pluginHost.loaded && !pageInfo">
          <div class="plugin-host-state-card">
            <h3>未找到插件桌面界面</h3>
            <p>
              插件 <code>{{ pluginId }}</code> 当前未启用，或未在 <code>plugin.json</code> 中声明 Level 2 桌面页面。
            </p>
            <div class="action-btns">
              <button type="button" class="primary btn-compact" @click="router.push('/plugins')">
                前往插件管理
              </button>
              <button type="button" class="btn-subtle btn-compact" @click="router.push('/overview')">
                返回运行概览
              </button>
            </div>
          </div>
        </template>

        <template v-else-if="userClosed">
          <div class="plugin-host-state-card">
            <h3>已关闭「{{ displayName }}」隔离视图</h3>
            <p>插件子 WebView 进程与会话凭证已释放，可随时重新打开。</p>
            <div class="action-btns">
              <button type="button" class="primary btn-compact" @click="reloadView">
                重新打开视图
              </button>
              <button type="button" class="btn-subtle btn-compact" @click="router.push('/overview')">
                返回运行概览
              </button>
            </div>
          </div>
        </template>

        <template v-else-if="isCurrentMounted && runtime.overlayDepth > 0">
          <div class="plugin-host-state-card">
            <h3>插件视图正在避让弹窗</h3>
            <p>已自动临时隐藏子 WebView 以保证全局弹窗正常交互，页面状态与运行内容保持存活，关闭弹窗后立即恢复。</p>
          </div>
        </template>

        <template v-else-if="isMounting || !isCurrentMounted">
          <div class="plugin-host-state-card">
            <span class="pulse-dot" aria-hidden="true" />
            <h3>正在初始化「{{ displayName }}」隔离视图…</h3>
            <p>正在签发插件作用域凭证并挂载独立原生子 WebView。</p>
          </div>
        </template>

        <template v-else>
          <div class="plugin-host-state-card is-subtle">
            <p>原生隔离视图 <code>{{ viewSnapshot?.label }}</code> 已挂载在此区域上方。</p>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>
