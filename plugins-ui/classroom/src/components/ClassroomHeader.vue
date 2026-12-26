<script setup lang="ts">
import { FcBadge, FcButton, FcTabs, type FcTabItem } from '@fuckclassroom/ui-kit'
import { computed } from 'vue'
import type { SessionStatus, TermItem, WorkspaceTabId } from '../types/classroom'
import { formatTermName } from '../utils/format'

const props = defineProps<{
  activeTab: WorkspaceTabId
  session: SessionStatus | null
  terms: TermItem[]
  selectedTermId: string
  courseCount: number
  liveCount: number
  downloadCount: number
  selectedCourseTitle: string | null
  fromCache?: boolean
  connected: boolean
  refreshing: boolean
  authBusy: 'login' | 'verify' | 'logout' | null
}>()

const emit = defineEmits<{
  (e: 'update:activeTab', tab: WorkspaceTabId): void
  (e: 'update:selectedTermId', termId: string): void
  (e: 'refresh'): void
  (e: 'auth-login'): void
  (e: 'auth-verify'): void
  (e: 'auth-logout'): void
}>()

const tabItems = computed<FcTabItem[]>(() => [
  {
    id: 'courses',
    label: '课程与直播',
    badge: props.liveCount > 0 ? `${props.liveCount} 直播` : props.courseCount || undefined,
  },
  {
    id: 'detail',
    label: props.selectedCourseTitle ? `课次 · ${truncateTitle(props.selectedCourseTitle)}` : '课次与播放器',
  },
  {
    id: 'downloads',
    label: '文件管理',
    badge: props.downloadCount > 0 ? props.downloadCount : undefined,
  },
])

const isLoggingIn = computed(
  () => Boolean(props.session?.is_logging_in) || props.authBusy === 'login' || props.authBusy === 'verify',
)

function truncateTitle(title: string): string {
  return title.length > 12 ? `${title.slice(0, 12)}…` : title
}

function onTabChange(id: string): void {
  if (id === 'courses' || id === 'detail' || id === 'downloads') {
    emit('update:activeTab', id)
  }
}

function onTermSelect(event: Event): void {
  const value = (event.target as HTMLSelectElement).value
  emit('update:selectedTermId', value)
}
</script>

<template>
  <header class="cr-header">
    <div class="cr-header__top">
      <div class="cr-header__brand">
        <div class="cr-header__title-row">
          <h1 class="cr-header__title">课程录播</h1>
          <FcBadge
            v-if="connected && isLoggingIn"
            tone="primary"
            dot
            pulse
            size="sm"
          >
            登录中…
          </FcBadge>
          <FcBadge
            v-else-if="connected && session?.is_logged_in"
            tone="success"
            dot
            size="sm"
          >
            已登录
          </FcBadge>
          <FcBadge
            v-else-if="connected"
            tone="warning"
            dot
            size="sm"
          >
            未登录
          </FcBadge>
          <FcBadge v-else tone="neutral" dot size="sm">
            独立预览
          </FcBadge>
          <span v-if="connected && fromCache" class="cr-cache-hint">本地缓存</span>
          <FcBadge
            v-if="liveCount > 0"
            tone="danger"
            dot
            pulse
            size="sm"
          >
            {{ liveCount }} 节直播中
          </FcBadge>
        </div>

      </div>

      <div class="cr-header__controls">
        <div v-if="terms.length > 0" class="cr-select-wrap">
          <label class="fc-sr-only" for="classroom-term-select">切换学期</label>
          <select
            id="classroom-term-select"
            class="cr-select"
            :value="selectedTermId"
            :disabled="!connected || refreshing"
            @change="onTermSelect"
          >
            <option value="">默认学期</option>
            <option value="__all__">全部学期</option>
            <option v-for="term in terms" :key="term.id" :value="term.id">
              {{ formatTermName(term) }}{{ term.current ? '（当前）' : '' }}
            </option>
          </select>
        </div>

        <div class="cr-header__auth-group">
          <FcButton
            v-if="!session?.is_logged_in"
            variant="primary"
            size="sm"
            :disabled="!connected || authBusy !== null || isLoggingIn"
            :loading="authBusy === 'login' || isLoggingIn"
            @click="emit('auth-login')"
          >
            {{ isLoggingIn ? '登录中…' : '登录' }}
          </FcButton>
          <FcButton
            variant="secondary"
            size="sm"
            :disabled="!connected || authBusy !== null || isLoggingIn"
            :loading="authBusy === 'verify'"
            @click="emit('auth-verify')"
          >
            检查登录状态
          </FcButton>
          <FcButton
            v-if="session?.is_logged_in"
            variant="ghost"
            size="sm"
            :disabled="!connected || authBusy !== null || isLoggingIn"
            :loading="authBusy === 'logout'"
            @click="emit('auth-logout')"
          >
            退出
          </FcButton>
        </div>

        <FcButton
          variant="secondary"
          size="sm"
          :disabled="!connected || (!session?.is_logged_in && activeTab !== 'downloads')"
          :title="!session?.is_logged_in && activeTab !== 'downloads' ? '请先登录课程录播' : '刷新'"
          :loading="refreshing"
          @click="emit('refresh')"
        >
          <template #icon>
            <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
              <path d="M13.5 8a5.5 5.5 0 1 1-1.3-3.6" />
              <path d="M13.5 2.5v2.9h-2.9" />
            </svg>
          </template>
          刷新
        </FcButton>
      </div>
    </div>

    <div class="cr-header__tabs">
      <FcTabs
        :items="tabItems"
        :model-value="activeTab"
        variant="underline"
        aria-label="课程录播工作区切换"
        @update:model-value="onTabChange"
      />
    </div>
  </header>
</template>
