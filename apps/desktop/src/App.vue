<script setup lang="ts">
import { computed, defineAsyncComponent, watch, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { isTauri, invoke } from '@tauri-apps/api/core'
import { getCurrentWindow } from '@tauri-apps/api/window'
import { diagnostics, favorites } from './preferences'
import NavIcon from './components/NavIcon.vue'
import CommandPalette from './components/CommandPalette.vue'
import type { VNode } from 'vue'
import { taskResult } from './taskResult'
import { RouterLink, RouterView, useRoute, useRouter } from 'vue-router'
import type { PluginNavItem, PopupMenuItem } from './bridge'
import AuthChallengeModal from './components/AuthChallengeModal.vue'
import BootstrapScreen from './components/BootstrapScreen.vue'
import MicroSlotBar from './components/MicroSlotBar.vue'
import UpdaterBanner from './components/UpdaterBanner.vue'
import { useAccountsStore } from './stores/accounts'
import { usePluginHostStore } from './stores/pluginHost'
import { usePluginsStore } from './stores/plugins'
import { useRuntimeStore } from './stores/runtime'
import { useSettingsStore } from './stores/settings'
import { useTasksStore } from './stores/tasks'
import { useUpdaterStore } from './stores/updater'

const runtime = useRuntimeStore()
const tasks = useTasksStore()
const plugins = usePluginsStore()
const pluginHost = usePluginHostStore()
useSettingsStore()
const accounts = useAccountsStore()
const updater = useUpdaterStore()
const route = useRoute()
const router = useRouter()
const unsubscribeNavigation = runtime.subscribeEvents((event, transport) => {
  if (transport === 'Snapshot' || event.runtime_generation !== runtime.generation) return
  const data = event.payload
  if (event.type === 'plugin.navigate' && data.from === route.params.pluginId &&
      typeof data.target === 'string' && pluginHost.hasPage(data.target) &&
      typeof data.course_id === 'string' && typeof data.lesson_id === 'string') {
    const query = data.target === 'classroom' && (!data.course_id || data.tab === 'downloads')
      ? { tab: data.tab === 'downloads' ? 'downloads' : 'courses' }
      : { course_id: data.course_id, lesson_id: data.lesson_id }
    void router.push({ path: '/plugin/' + data.target, query })
  }
  if (event.type === 'task.completed' && data.auto_open_result === true && typeof data.result_url === 'string') {
    const path = taskResult(data.result_url)
    if (path) void router.push(path)
  }
})
onUnmounted(unsubscribeNavigation)


const primary = [
  { url: '/overview', label: '主页', icon: 'home' },
  { url: '/tasks', label: '任务', icon: 'tasks' },
  { url: '/plugins', label: '插件', icon: 'plugins' },
  { url: '/accounts', label: '账户', icon: 'accounts' },
]
const settingsLink = { url: '/settings', label: '设置', icon: 'settings' }
const DevSourceIndicator = import.meta.env.DEV
  ? defineAsyncComponent(() => import('./components/DevSourceIndicator.vue'))
  : null
const isDevHost = ref(import.meta.env.DEV && !isTauri())
const showDevSource = computed(
  () => import.meta.env.DEV && isDevHost.value && runtime.bootstrap.runtimeMode !== 'bundled',
)
const devSourceCommand = import.meta.env.DEV
  ? computed(() => (showDevSource.value ? [{ url: '/dev-source', label: '数据源', icon: 'dev' }] : []))
  : computed(() => [] as { url: string; label: string; icon: string }[])
const developerLinks = [
  { url: '/events', label: '事件诊断', icon: 'dev' },
  { url: '/isolation', label: '插件隔离', icon: 'dev' },
  { url: '/media', label: '媒体验证', icon: 'dev' },
]
const isPluginHostRoute = computed(() => route.path.startsWith('/plugin/'))
const links = computed(() => [
  ...primary,
  ...pluginHost.navItems.map(item => ({
    url: pluginNavTarget(item), label: item.label, icon: item.plugin_id,
  })).sort((a,b) => Number(favorites.value.includes(b.icon)) - Number(favorites.value.includes(a.icon))),
  ...(diagnostics.value ? developerLinks.filter(item => !runtime.isDesktopBackend || item.url === '/events') : []),
])
const commands = computed(() => [...links.value, ...devSourceCommand.value, settingsLink, { url: '/about', label: '关于', icon: 'settings' }])
const title = computed(() => commands.value.find(item => item.url === route.path)?.label)
const compact = ref(false)
const nav = ref<HTMLElement>()
const indicator = ref<HTMLElement>()
const palette = ref(false)
const menu = ref<PopupMenuItem[]>([])
const welcome = ref(!localStorage.getItem('fc.onboarded'))
const onboarding = computed(() => welcome.value || runtime.showBootstrapOverlay)
const desktop = isTauri() ? getCurrentWindow() : null
const back = ref(false)
const direction = ref('forward')
let position = history.state?.position ?? 0

function alignNav() {
  const active = nav.value?.querySelector<HTMLElement>('.active')
  if (!nav.value || !indicator.value) return
  const y = (active?.getBoundingClientRect().top ?? 0) - nav.value.getBoundingClientRect().top
  indicator.value.style.opacity = active && y >= 0 && y < nav.value.clientHeight ? '1' : '0'
  indicator.value.style.transform = 'translateY(' + (y + 10) + 'px)'
}
watch([() => route.fullPath, links, compact], async () => {
  menu.value = []
  const next = history.state?.position ?? 0
  back.value = Boolean(history.state?.back)
  direction.value = next < position ? 'back' : 'forward'
  position = next
  await nextTick()
  alignNav()
}, { immediate: true })
const scrollPositions = new Map<string, number>()
watch(() => route.path, (nextPath, prevPath) => {
  if (!diagnostics.value && developerLinks.some(link => link.url === nextPath)) {
    void router.replace('/settings')
    return
  }
  const scroller = document.querySelector<HTMLElement>('.stage-content')
  if (scroller && prevPath && !prevPath.startsWith('/plugin/')) {
    scrollPositions.set(prevPath, scroller.scrollTop)
  }
  if (!nextPath.startsWith('/plugin/')) {
    const savedTop = scrollPositions.get(nextPath) ?? 0
    void nextTick(() => {
      document.querySelector<HTMLElement>('.stage-content')?.scrollTo(0, savedTop)
    })
  }
})
watch(() => runtime.theme, async theme => {
  if (!desktop) return
  const enabled = await invoke<boolean>('sync_mica', { dark: theme === 'dark' }).catch(() => false)
  document.documentElement.classList.toggle('mica', enabled)
}, { immediate: true })
watch(onboarding, open => { void runtime.setOverlayOpen(open) }, { immediate: true })
watch(() => accounts.shouldShowChallengeModal || onboarding.value, blocked => {
  if (blocked) palette.value = false
})

function keydown(event: KeyboardEvent) {
  if (event.key === 'Escape') menu.value = []
  if (event.ctrlKey && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    menu.value = []
    if (!runtime.overlayDepth && !onboarding.value) palette.value = true
  }
}

function pluginNavTarget(item: PluginNavItem): string {
  if (pluginHost.hasPage(item.plugin_id)) {
    if (item.plugin_id === 'classroom' && item.id === 'downloads') return '/plugin/classroom?tab=downloads'
    return `/plugin/${item.plugin_id}`
  }
  if (item.route && item.route.startsWith('/')) {
    return item.route
  }
  return '/plugins'
}

async function openQuickActionsMenu(event: MouseEvent) {
  const target = event.currentTarget as HTMLElement | null
  const rect = target?.getBoundingClientRect()
  const position = rect
    ? { x: Math.round(rect.left), y: Math.round(rect.bottom + 4) }
    : undefined

  const items: PopupMenuItem[] = [
    {
      id: 'check_update',
      enabled: updater.isConfigured || updater.isReadyToInstall,
      label: updater.isReadyToInstall
        ? `重启并安装更新 (v${updater.status.availableVersion})`
        : updater.isConfigured
          ? '检查应用更新'
          : '检查更新',
    },
    {
      id: 'restart_sidecar',
      label: '重启后台服务',
    },
    { id: '', label: '', separator: true },
    {
      id: 'open_data_dir',
      label: '打开数据目录',
    },
    {
      id: 'open_logs_dir',
      label: '打开日志目录',
    },
    { id: '', label: '', separator: true },
    {
      id: 'toggle_theme',
      label: runtime.theme === 'dark' ? '切换为浅色主题' : '切换为深色主题',
    },
  ]

  items.push({ id: 'welcome', label: '快速设置' })
  if (!isPluginHostRoute.value) {
    menu.value = menu.value.length ? [] : items
    return
  }
  runAction(await runtime.showNativePopupMenu(items, position))
}

function runAction(selected: string | null) {
  menu.value = []
  if (selected === 'welcome') welcome.value = true
  if (!selected) return

  if (selected === 'check_update') {
    if (updater.isReadyToInstall) {
      void updater.requestInstallUpdate()
    } else {
      void updater.checkForUpdates()
    }
  } else if (selected === 'restart_sidecar') {
    void runtime.restartSidecar()
  } else if (selected === 'open_data_dir') {
    void runtime.openManagedDir('data')
  } else if (selected === 'open_logs_dir') {
    void runtime.openManagedDir('logs')
  } else if (selected === 'toggle_theme') {
    runtime.setTheme(runtime.theme === 'dark' ? 'light' : 'dark')
  }
}


onMounted(() => {
  window.addEventListener('resize', alignNav)
  window.addEventListener('keydown', keydown)
  if (import.meta.env.DEV && isTauri()) {
    void invoke<boolean>('is_dev_build')
      .then((flag) => { isDevHost.value = Boolean(flag) })
      .catch(() => { isDevHost.value = false })
  }
  void runtime.init()
  void updater.init()
})
onUnmounted(() => {
  window.removeEventListener('resize', alignNav)
  window.removeEventListener('keydown', keydown)
  updater.dispose()
  runtime.dispose()
})
</script>

<template>
  <div class="desktop-shell" @pointerdown="!($event.target as Element).closest('#btn-more,.flyout') && (menu = [])">
    <header class="titlebar" data-tauri-drag-region>
      <div class="tb-left" data-tauri-drag-region>
        <button class="icon-btn" id="btn-back" title="返回" :disabled="!back || onboarding" @click="router.back()">
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M10 3.5L5.5 8 10 12.5"/></svg>
        </button>
        <button class="icon-btn" id="btn-nav-toggle" :title="compact ? '展开导航栏' : '折叠导航栏'" :disabled="onboarding" @click="compact = !compact" >
          <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M2.5 4h11M2.5 8h11M2.5 12h11"/></svg>
        </button>
        <div class="tb-brand" data-tauri-drag-region>
          <div class="app-mark" aria-hidden="true">
            <!-- Matches apps/desktop/src-tauri/icons/icon.png (Windows taskbar icon) 1:1 without data: URI CSP blocks -->
            <svg width="20" height="20" viewBox="0 0 128 128" fill="none" shape-rendering="geometricPrecision">
              <rect x="4" y="4" width="120" height="120" rx="24" fill="#375BD2" />
              <rect x="33" y="33" width="63" height="10" fill="#FFFFFF" />
              <rect x="33" y="60" width="52" height="10" fill="#FFFFFF" />
              <rect x="33" y="87" width="39" height="10" fill="#FFFFFF" />
            </svg>
          </div>
          <span class="tb-title">FuckClassroom</span>
        </div>
      </div>

      <button class="tb-search" id="btn-cmd" :disabled="onboarding" @click="palette = true" type="button">
        <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"><circle cx="7" cy="7" r="4.8"/><path d="M10.8 10.8L14 14" stroke-linecap="round"/></svg>
        <span>搜索课程、笔记或功能</span>
        <span class="kbd">Ctrl K</span>
      </button>

      <div class="tb-right" data-tauri-drag-region>
        <component :is="DevSourceIndicator" v-if="DevSourceIndicator && showDevSource && !onboarding" />
        <button v-if="accounts.hasActiveChallenge && !accounts.shouldShowChallengeModal" @click="accounts.reopenChallengeModal()">待验证</button>
        <button v-if="runtime.toasts.length" class="toast-chip" role="status" @click="runtime.dismissToast(runtime.toasts[0].id)">{{ runtime.toasts[0].text }}</button>
        <div id="plugin-actions" />
        <button class="tb-activity" id="btn-activity" v-if="tasks.runningCount && !onboarding" @click="router.push('/tasks')">
          <span class="spin-ring"></span>
          <span id="activity-label">{{ tasks.runningCount }} 个任务</span>
        </button>
        <button
          class="icon-btn"
          id="btn-theme"
          @click="runtime.setTheme(runtime.theme === 'dark' ? 'light' : 'dark')"
          :title="runtime.theme === 'dark' ? '切换为浅色主题' : '切换为深色主题'"
          :aria-label="runtime.theme === 'dark' ? '切换为浅色主题' : '切换为深色主题'"
        >
          <svg v-if="runtime.theme === 'dark'" width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round">
            <circle cx="8" cy="8" r="3" />
            <path d="M8 1.75v1.5M8 12.75v1.5M1.75 8h1.5M12.75 8h1.5M3.58 3.58l1.06 1.06M11.36 11.36l1.06 1.06M12.42 3.58l-1.06 1.06M4.64 11.36l-1.06 1.06" />
          </svg>
          <svg v-else width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
            <path d="M13.2 9.6A5.2 5.2 0 1 1 6.4 2.8a4.2 4.2 0 0 0 6.8 6.8Z" />
          </svg>
        </button>
        <button class="icon-btn" id="btn-more" :disabled="onboarding" @click="openQuickActionsMenu" title="更多">
          <svg width="15" height="15" viewBox="0 0 16 16" fill="currentColor"><circle cx="3.5" cy="8" r="1.15"/><circle cx="8" cy="8" r="1.15"/><circle cx="12.5" cy="8" r="1.15"/></svg>
        </button>
        <div v-if="desktop" class="captions">
          <button class="cap-btn" title="最小化" @click="desktop.minimize()">
            <svg width="10" height="10" viewBox="0 0 10 10"><path d="M1 5h8" stroke="currentColor" stroke-width="1.1"/></svg>
          </button>
          <button class="cap-btn" title="最大化" @click="desktop.toggleMaximize()">
            <svg width="10" height="10" viewBox="0 0 10 10"><rect x="1.5" y="1.5" width="7" height="7" rx="1" fill="none" stroke="currentColor" stroke-width="1.1"/></svg>
          </button>
          <button class="cap-btn close" title="关闭" @click="desktop.close()">
            <svg width="10" height="10" viewBox="0 0 10 10"><path d="M1.8 1.8l6.4 6.4M8.2 1.8l-6.4 6.4" stroke="currentColor" stroke-width="1.15" stroke-linecap="round"/></svg>
          </button>
        </div>
      </div>
    </header>
    <Transition name="pop">
      <div v-if="menu.length" class="flyout open">
        <template v-for="(item,i) of menu" :key="i">
          <div v-if="item.separator" class="flyout-sep" />
          <button v-else class="flyout-item" :disabled="item.enabled === false" @click="runAction(item.id)">{{ item.label }}</button>
        </template>
        <MicroSlotBar slot-name="topbar.actions" compact />
      </div>
    </Transition>
    <div class="body-split" :inert="onboarding">
      <aside ref="nav" class="nav" :class="{ compact }">
        <div ref="indicator" class="nav-indicator" />
        <nav class="nav-scroll" @scroll="alignNav">
          <template v-for="(item,i) in links" :key="item.url">
            <div v-if="i === primary.length" class="nav-sep" />
            <RouterLink :to="item.url" class="nav-item" :title="item.label"
              :class="{active: item.url === (route.query.tab === 'downloads' ? route.path + '?tab=downloads' : route.path)}">
              <NavIcon :name="item.icon" />
              <span class="nav-lbl">{{ item.label }}</span>
              <span v-if="item.icon === 'tasks' && tasks.runningCount" class="nav-count">{{ tasks.runningCount }}</span>
            </RouterLink>
          </template>
        </nav>
        <div class="nav-footer">
          <RouterLink to="/settings" class="nav-item" active-class="active" title="设置">
            <NavIcon name="settings" /><span class="nav-lbl">设置</span>
          </RouterLink>
        </div>
      </aside>
      <main class="canvas">
        <div v-if="plugins.sidecarRestartRequired" class="shell-alert-banner tone-amber">
          更新后需要重启后台服务
          <button class="primary" @click="runtime.restartSidecar()">立即重启</button>
        </div>
        <UpdaterBanner mode="banner" />
        <div class="stage-content scroll" :class="{ 'is-plugin-host': isPluginHostRoute }">
          <div :class="isPluginHostRoute ? 'plugin-frame' : 'page'">
            <div v-if="!isPluginHostRoute && title" class="page-head">
              <h1 class="page-title">{{ title }}</h1>
              <div v-if="route.path === '/overview' && pluginHost.hasPage('classroom')" class="actions">
                <button @click="router.push('/plugin/classroom?tab=downloads')">本地文件</button>
                <button class="primary" @click="router.push('/plugin/classroom')">全部课程</button>
              </div>
            </div>
            <RouterView v-slot="{ Component }: { Component: VNode }">
              <Transition :name="direction" :css="!isPluginHostRoute">
                <KeepAlive :max="12" :exclude="['PluginHostView', 'MediaLab']"><component :is="Component" /></KeepAlive>
              </Transition>
            </RouterView>
          </div>
        </div>
      </main>
    </div>
    <Transition name="welcome">
      <BootstrapScreen v-if="onboarding" :welcome="welcome" @finish="welcome = false" />
    </Transition>
    <CommandPalette v-if="palette && !accounts.shouldShowChallengeModal && !onboarding" :items="commands" @close="palette = false" />
    <AuthChallengeModal />
  </div>
</template>
