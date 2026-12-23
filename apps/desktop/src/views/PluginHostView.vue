<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import type { PluginViewBounds, PopupMenuItem } from '../bridge'
import { diagnostics } from '../preferences'
import NavIcon from '../components/NavIcon.vue'
import MicroSlotBar from '../components/MicroSlotBar.vue'
import { usePluginHostStore } from '../stores/pluginHost'
import { usePluginsStore } from '../stores/plugins'
import { useRuntimeStore } from '../stores/runtime'
import { useUpdaterStore } from '../stores/updater'

defineOptions({ name: 'PluginHostView' })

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
    width: Math.round(x + width) - Math.round(x),
    height: Math.round(y + height) - Math.round(y),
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
  if (diagnostics.value && ['course_selection', 'transcription'].includes(id)) search.set('diagnostics', '1')
  for (const key of ['tab', 'course_id', 'lesson_id']) {
    const value = route.query[key]
    if (typeof value === 'string' && /^[a-zA-Z0-9_.-]{1,128}$/.test(value)) search.set(key, value)
  }
  const q = route.query.q
  if (id === 'classroom' && search.get('tab') === 'downloads' && typeof q === 'string' && q.length <= 120) {
    search.set('q', q)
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

  const snapshot = await pluginHost.openPluginPage(id, bounds, {
    forceReload: options?.forceReload,
    search: search.toString(),
  })
  if (snapshot && isMountedOnHost && pluginId.value === id) {
    await runtime.setPluginHostActive(true)
    if (isMountedOnHost && pluginId.value === id) {
      scheduleResize(true)
    }
  }
}

async function reloadView() {
  userClosed.value = false
  reloadNonce.value += 1
  await ensureMounted({ forceReload: true })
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
      label: '刷新',
      enabled: Boolean(pageInfo.value) && runtime.ready,
    },
    {
      id: 'keep_alive',
      label: '在后台保留页面',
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
  void ensureMounted()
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
    <Teleport to="#plugin-actions">
        <MicroSlotBar
          v-if="pluginId"
          :slot-name="`plugin.${pluginId}.toolbar`"
          :context-params="{ plugin_id: pluginId }"
          compact
        />
      <button class="icon-btn" title="插件操作" @click="openMoreMenu"><NavIcon name="plugins" /></button>
    </Teleport>
    <div ref="viewportRef" class="plugin-host-viewport">
      <div class="plugin-host-placeholder">
        <template v-if="pluginHost.mountError">
          <div class="plugin-host-state-card is-error">
            <h3>插件打开失败</h3>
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
              请在插件中检查是否已启用。
            </p>
            <div class="action-btns">
              <button type="button" class="primary btn-compact" @click="router.push('/plugins')">
                前往插件管理
              </button>
              <button type="button" class="btn-subtle btn-compact" @click="router.push('/overview')">
                返回主页
              </button>
            </div>
          </div>
        </template>

        <template v-else-if="userClosed">
          <div class="plugin-host-state-card">
            <h3>已关闭「{{ displayName }}」</h3>

            <div class="action-btns">
              <button type="button" class="primary btn-compact" @click="reloadView">
                重新打开视图
              </button>
              <button type="button" class="btn-subtle btn-compact" @click="router.push('/overview')">
                返回主页
              </button>
            </div>
          </div>
        </template>

        <template v-else-if="isMounting || !isCurrentMounted">
          <span>正在打开{{ displayName }}…</span>
        </template>
      </div>
    </div>
  </div>
</template>
