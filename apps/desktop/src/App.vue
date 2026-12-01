<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import type { VNode } from 'vue'
import { RouterLink, RouterView, useRoute } from 'vue-router'
import AuthChallengeModal from './components/AuthChallengeModal.vue'
import BootstrapScreen from './components/BootstrapScreen.vue'
import { useAccountsStore } from './stores/accounts'
import { usePluginsStore } from './stores/plugins'
import { useRuntimeStore } from './stores/runtime'
import { useSettingsStore } from './stores/settings'
import { useTasksStore } from './stores/tasks'

const runtime = useRuntimeStore()
const tasks = useTasksStore()
const plugins = usePluginsStore()
const settings = useSettingsStore()
const accounts = useAccountsStore()
const route = useRoute()

type NavItem = {
  url: string
  label: string
  subtitle: string
  icon: 'overview' | 'plugins' | 'tasks' | 'settings' | 'accounts' | 'activity' | 'shield' | 'play'
}

const primaryNav: NavItem[] = [
  {
    url: '/overview',
    label: '运行概览',
    subtitle: '桌面运行时状态、托管目录与本地后端控制',
    icon: 'overview',
  },
  {
    url: '/plugins',
    label: '插件与市场',
    subtitle: '管理已安装插件、一键补齐依赖并浏览官方插件市场',
    icon: 'plugins',
  },
  {
    url: '/tasks',
    label: '任务中心',
    subtitle: '经由 Rust Event Hub 实时同步的任务进度、日志与取消控制',
    icon: 'tasks',
  },
  {
    url: '/settings',
    label: '通用设置',
    subtitle: '按插件分组的声明式配置表单与本地缓存占用概览',
    icon: 'settings',
  },
  {
    url: '/accounts',
    label: '账户中心',
    subtitle: '统一桂电凭据管理、WebVPN 网关状态与登录二次验证',
    icon: 'accounts',
  },
]

const diagnosticNav: NavItem[] = [
  {
    url: '/events',
    label: '事件流监视器',
    subtitle: '观测 Event 与 Channel 推送的原始事件信封与快照恢复',
    icon: 'activity',
  },
  {
    url: '/isolation',
    label: '插件隔离实验室',
    subtitle: 'Phase 0 子 WebView 权限边界与浮层遮挡回归验证',
    icon: 'shield',
  },
  {
    url: '/media',
    label: '媒体验证台',
    subtitle: 'Phase 0 Range HMAC 音频流与 hls.js 鉴权播放回归验证',
    icon: 'play',
  },
]

const diagnosticsOpen = ref(false)
const allNav = [...primaryNav, ...diagnosticNav]

const currentNav = computed(() => {
  const matched = allNav.find((item) => route.path.startsWith(item.url))
  if (matched && diagnosticNav.some((item) => item.url === matched.url)) {
    diagnosticsOpen.value = true
  }
  return matched ?? primaryNav[0]
})

const runtimeStatusText = computed(() => {
  if (runtime.ready) return 'Sidecar 在线'
  if (runtime.bootstrap.phase === 'failed' || runtime.connectionError) return '后端异常'
  return '启动中…'
})

onMounted(() => {
  void runtime.init()
})

onUnmounted(() => {
  runtime.dispose()
})
</script>

<template>
  <div class="desktop-shell">
    <aside class="nav-rail" aria-label="主导航">
      <div class="rail-brand">
        <div class="brand-emblem" aria-hidden="true">
          <svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <rect x="3" y="4" width="18" height="14" rx="2.5" />
            <path d="M8 21h8" />
            <path d="M12 18v3" />
            <path d="m9.5 11 2 2 3.5-4" />
          </svg>
        </div>
        <div class="brand-meta">
          <strong>FuckClassroom</strong>
          <span>桌面工作台 · v{{ runtime.runtimeInfo?.app_version ?? '0.3' }}</span>
        </div>
      </div>

      <nav class="rail-nav" aria-label="桌面功能">
        <div class="rail-section-label">工作台</div>
        <RouterLink v-for="item in primaryNav" :key="item.url" :to="item.url" class="rail-link">
          <span class="rail-icon" aria-hidden="true">
            <svg v-if="item.icon === 'overview'" viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
              <rect x="3" y="3" width="7.5" height="7.5" rx="1.5" />
              <rect x="13.5" y="3" width="7.5" height="7.5" rx="1.5" />
              <rect x="3" y="13.5" width="7.5" height="7.5" rx="1.5" />
              <rect x="13.5" y="13.5" width="7.5" height="7.5" rx="1.5" />
            </svg>
            <svg v-else-if="item.icon === 'plugins'" viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
              <path d="M12 2 4 6.5v11L12 22l8-4.5v-11L12 2z" />
              <path d="M12 22v-9.5" />
              <path d="M20 6.5 12 12.5 4 6.5" />
            </svg>
            <svg v-else-if="item.icon === 'tasks'" viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
              <path d="M9 11l3 3L22 4" />
              <path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11" />
            </svg>
            <svg v-else-if="item.icon === 'settings'" viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
              <circle cx="12" cy="12" r="3" />
              <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
            </svg>
            <svg v-else viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
              <circle cx="12" cy="8" r="4" />
              <path d="M4.5 20a7.5 7.5 0 0 1 15 0" />
            </svg>
          </span>
          <span class="rail-label">{{ item.label }}</span>
          <span v-if="item.url === '/tasks' && tasks.runningCount" class="rail-badge active">
            {{ tasks.runningCount }}
          </span>
          <span v-else-if="item.url === '/plugins' && plugins.issueCount" class="rail-badge warn">
            {{ plugins.issueCount }}
          </span>
          <span v-else-if="item.url === '/settings' && settings.dirtyCount" class="rail-badge active">
            {{ settings.dirtyCount }}
          </span>
          <span v-else-if="item.url === '/accounts' && accounts.hasActiveChallenge" class="rail-badge warn">
            1
          </span>
        </RouterLink>

        <div class="rail-divider" />

        <button
          type="button"
          class="rail-collapse-trigger"
          :aria-expanded="diagnosticsOpen"
          @click="diagnosticsOpen = !diagnosticsOpen"
        >
          <span>开发诊断</span>
          <svg
            class="chevron"
            :class="{ open: diagnosticsOpen }"
            viewBox="0 0 16 16"
            width="13"
            height="13"
            fill="none"
            stroke="currentColor"
            stroke-width="1.8"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <path d="m6 4 4 4-4 4" />
          </svg>
        </button>

        <div v-show="diagnosticsOpen" class="rail-sublist">
          <RouterLink v-for="item in diagnosticNav" :key="item.url" :to="item.url" class="rail-link rail-link-sub">
            <span class="rail-icon" aria-hidden="true">
              <svg v-if="item.icon === 'activity'" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
                <polyline points="22 12 18 12 15 20 9 4 6 12 2 12" />
              </svg>
              <svg v-else-if="item.icon === 'shield'" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
                <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
                <path d="m9 12 2 2 4-4" />
              </svg>
              <svg v-else viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
                <circle cx="12" cy="12" r="9.5" />
                <polygon points="10 8.5 16 12 10 15.5 10 8.5" fill="currentColor" stroke="none" />
              </svg>
            </span>
            <span class="rail-label">{{ item.label }}</span>
            <span v-if="item.url === '/events' && runtime.events.length" class="rail-badge">
              {{ runtime.events.length }}
            </span>
          </RouterLink>
        </div>
      </nav>

      <div class="rail-footer">
        <div class="host-capsule">
          <div class="host-capsule-row">
            <span class="status-dot" :class="{ online: runtime.ready, error: runtime.bootstrap.phase === 'failed' || !!runtime.connectionError }" />
            <strong>{{ runtimeStatusText }}</strong>
            <span class="host-gen">Gen {{ runtime.generation ?? '—' }}</span>
          </div>
          <div class="host-capsule-meta">
            <span>{{ runtime.bootstrap.runtimeMode === 'bundled' ? '托管环境' : '开发模式' }}</span>
            <span>·</span>
            <span>{{ runtime.runtimeInfo?.installer_mode ?? '—' }}</span>
          </div>
        </div>
      </div>
    </aside>

    <div class="main-stage">
      <header class="stage-topbar">
        <div class="stage-heading">
          <h1>{{ currentNav.label }}</h1>
          <p>{{ currentNav.subtitle }}</p>
        </div>

        <div class="stage-utilities">
          <div v-if="runtime.toasts.length" class="topbar-toasts" aria-live="polite">
            <button
              v-for="toast in runtime.toasts"
              :key="toast.id"
              type="button"
              class="toast-chip"
              :class="`tone-${toast.tone}`"
              @click="runtime.dismissToast(toast.id)"
            >
              <span>{{ toast.text }}</span>
            </button>
          </div>

          <button
            v-if="accounts.hasActiveChallenge && !accounts.shouldShowChallengeModal"
            type="button"
            class="toast-chip tone-warning"
            @click="accounts.reopenChallengeModal()"
          >
            <span class="pulse-dot" />
            <span>待完成二次验证</span>
          </button>

          <button
            type="button"
            class="btn-subtle"
            title="在资源管理器中打开日志目录"
            @click="runtime.openManagedDir('logs')"
          >
            日志目录
          </button>

          <div class="theme-toggle" role="group" aria-label="界面主题">
            <button
              type="button"
              class="theme-option"
              :class="{ active: runtime.theme === 'light' }"
              :aria-pressed="runtime.theme === 'light'"
              @click="runtime.setTheme('light')"
            >
              浅色
            </button>
            <button
              type="button"
              class="theme-option"
              :class="{ active: runtime.theme === 'dark' }"
              :aria-pressed="runtime.theme === 'dark'"
              @click="runtime.setTheme('dark')"
            >
              深色
            </button>
          </div>
        </div>
      </header>

      <main class="stage-content">
        <RouterView v-slot="{ Component }: { Component: VNode }">
          <KeepAlive include="IsolationLab">
            <component :is="Component" />
          </KeepAlive>
        </RouterView>
      </main>
    </div>

    <BootstrapScreen v-if="runtime.showBootstrapOverlay" />
    <AuthChallengeModal />
  </div>
</template>
