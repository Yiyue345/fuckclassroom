<script setup lang="ts">
import { computed, onMounted, onUnmounted } from 'vue'
import type { VNode } from 'vue'
import { RouterLink, RouterView, useRoute } from 'vue-router'
import { useLabStore } from './store'

const lab = useLabStore()
const route = useRoute()

type NavItem = {
  url: string
  group: string
  label: string
  subtitle: string
  icon: 'shield' | 'play' | 'activity'
}

const navItems: NavItem[] = [
  {
    url: '/isolation',
    group: '安全与隔离',
    label: '插件隔离实验室',
    subtitle: '对比跨源沙箱 iframe 与 Tauri 子 WebView 的权限边界与浮层遮挡表现',
    icon: 'shield',
  },
  {
    url: '/media',
    group: '数据面验证',
    label: '媒体与流式传输',
    subtitle: '验证路径绑定可复用 Range HMAC 音频流与 hls.js Bearer 鉴权播放',
    icon: 'play',
  },
  {
    url: '/events',
    group: '事件与诊断',
    label: '事件中心监视器',
    subtitle: '观测 Sidecar → Rust Event Hub 经 Event 与 Channel 推送的完整事件流',
    icon: 'activity',
  },
]

const currentNav = computed(() => navItems.find((item) => route.path.startsWith(item.url)) ?? navItems[0])
const shortSession = computed(() => lab.config?.sessionId ? `${lab.config.sessionId.slice(0, 8)}…` : '未分配')
const statusText = computed(() => {
  if (lab.ready) return 'Sidecar 已就绪'
  if (lab.connectionError) return 'Sidecar 连接失败'
  return '正在连接 Sidecar…'
})

onMounted(lab.connect)
onUnmounted(lab.disconnect)
</script>

<template>
  <div class="desktop-app">
    <aside class="sidebar" aria-label="主导航">
      <div class="brand">
        <div class="brand-mark" aria-hidden="true">
          <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <rect x="3" y="4" width="18" height="14" rx="2.5" />
            <path d="M8 21h8" />
            <path d="M12 18v3" />
            <path d="m9.5 11 2 2 3.5-4" />
          </svg>
        </div>
        <div class="brand-copy">
          <strong>FuckClassroom</strong>
          <span>桌面端 v0.3 · Phase 0</span>
        </div>
      </div>

      <nav class="nav-list" aria-label="Phase 0 实验模块">
        <div class="nav-section-title">原型验证实验室</div>
        <RouterLink v-for="item in navItems" :key="item.url" :to="item.url" class="nav-item">
          <span class="nav-icon" aria-hidden="true">
            <svg v-if="item.icon === 'shield'" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
              <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
              <path d="m9 12 2 2 4-4" />
            </svg>
            <svg v-else-if="item.icon === 'play'" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
              <circle cx="12" cy="12" r="9.5" />
              <polygon points="10 8.5 16 12 10 15.5 10 8.5" fill="currentColor" stroke="none" />
            </svg>
            <svg v-else viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
              <polyline points="22 12 18 12 15 20 9 4 6 12 2 12" />
            </svg>
          </span>
          <span class="nav-text">
            <span class="nav-label">{{ item.label }}</span>
            <span class="nav-group">{{ item.group }}</span>
          </span>
          <span v-if="item.url === '/events' && lab.events.length" class="nav-badge">{{ lab.events.length }}</span>
        </RouterLink>
      </nav>

      <div class="sidebar-footer">
        <div class="runtime-card">
          <div class="runtime-status">
            <span class="status-dot" :class="{ online: lab.ready, error: !!lab.connectionError }" />
            <strong>{{ statusText }}</strong>
          </div>
          <dl class="runtime-meta">
            <div>
              <dt>运行代次</dt>
              <dd>Gen {{ lab.generation ?? '—' }}</dd>
            </div>
            <div>
              <dt>会话 ID</dt>
              <dd :title="lab.config?.sessionId ?? ''">{{ shortSession }}</dd>
            </div>
          </dl>
          <button v-if="!lab.ready" type="button" class="btn-subtle btn-block" @click="lab.connect">
            重新连接
          </button>
        </div>
      </div>
    </aside>

    <div class="workspace">
      <header class="topbar">
        <div class="topbar-title">
          <h1>{{ currentNav.label }}</h1>
          <p>{{ currentNav.subtitle }}</p>
        </div>
        <div class="topbar-actions">
          <div class="theme-toggle" role="group" aria-label="界面主题切换">
            <button
              type="button"
              class="theme-option"
              :class="{ active: lab.theme === 'light' }"
              :aria-pressed="lab.theme === 'light'"
              @click="lab.setTheme('light')"
            >
              <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <circle cx="12" cy="12" r="4" />
                <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41" />
              </svg>
              浅色
            </button>
            <button
              type="button"
              class="theme-option"
              :class="{ active: lab.theme === 'dark' }"
              :aria-pressed="lab.theme === 'dark'"
              @click="lab.setTheme('dark')"
            >
              <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z" />
              </svg>
              深色
            </button>
          </div>
        </div>
      </header>

      <div v-if="lab.connectionError" class="banner-alert" role="alert">
        <div class="banner-alert-copy">
          <strong>无法连接至本地 Python Sidecar</strong>
          <span>{{ lab.connectionError }}</span>
        </div>
        <button type="button" class="btn-danger-outline" @click="lab.connect">重试连接</button>
      </div>

      <main class="workspace-body">
        <RouterView v-slot="{ Component }: { Component: VNode }">
          <KeepAlive include="IsolationLab">
            <component :is="Component" />
          </KeepAlive>
        </RouterView>
      </main>
    </div>
  </div>
</template>
