<script setup lang="ts">
import { FcExpander } from '../../../../packages/ui-kit/src/components/FcExpander'
import { invoke, isTauri } from '@tauri-apps/api/core'
import { computed, onMounted, ref, watch } from 'vue'
import { errorText } from '../bridge'
import { useRuntimeStore } from '../stores/runtime'

type DevSourceSnapshot = {
  dev_mode: boolean
  academic_source: 'real' | 'mock'
  mock_base_url: string
  mock_server: { reachable: boolean; url: string; error: string }
}

type HostMockStatus = {
  running: boolean
  managed: boolean
  url: string
  port: number
}

type FeaturedLesson = {
  lesson_id: number
  course_name: string
  lesson_name: string
  selected_count: number
  max_count: number
  is_full: boolean
}

type LabGroupRow = {
  course_name: string
  group_id: string
  name: string
  has_select: boolean
  select_count: number
  max_count: number
}

type MockWorldState = {
  config: { latency_ms: number; force_auth_expired: boolean }
  featured_lessons: FeaturedLesson[]
  lab_groups: LabGroupRow[]
}

const runtime = useRuntimeStore()

const loading = ref(false)
const switching = ref(false)
const busy = ref('')
const loadError = ref('')

const snapshot = ref<DevSourceSnapshot | null>(null)
const hostStatus = ref<HostMockStatus | null>(null)
const mockState = ref<MockWorldState | null>(null)
const mockUrlInput = ref('http://127.0.0.1:18765')
const latencyInput = ref(0)

const isMock = computed(() => snapshot.value?.academic_source === 'mock')
const online = computed(() => Boolean(snapshot.value?.mock_server?.reachable))

const parsedPort = computed<number>(() => {
  try {
    const port = Number(new URL(mockUrlInput.value.trim()).port || '18765')
    return Number.isInteger(port) && port >= 1024 && port <= 65535 ? port : 18765
  } catch {
    return 18765
  }
})

async function refreshHostStatus() {
  if (!isTauri()) return
  try {
    hostStatus.value = await invoke<HostMockStatus>('get_dev_mock_server_status', { port: parsedPort.value })
  } catch {
    hostStatus.value = null
  }
}

async function refreshMockState() {
  if (!online.value) {
    mockState.value = null
    return
  }
  try {
    const data = await runtime.request<MockWorldState>('/api/v1/dev/mock/state')
    mockState.value = data
    latencyInput.value = Number(data.config?.latency_ms ?? 0)
  } catch {
    mockState.value = null
  }
}

async function fetchStatus() {
  if (!import.meta.env.DEV || runtime.bootstrap.runtimeMode === 'bundled') return
  if (!runtime.ready || !runtime.isDesktopBackend) return
  loading.value = true
  loadError.value = ''
  try {
    const data = await runtime.request<DevSourceSnapshot>('/api/v1/dev/data-source')
    snapshot.value = data
    mockUrlInput.value = data.mock_base_url || 'http://127.0.0.1:18765'
    await Promise.all([refreshHostStatus(), refreshMockState()])
  } catch (err) {
    loadError.value = errorText(err)
  } finally {
    loading.value = false
  }
}

async function startServer(): Promise<boolean> {
  if (!isTauri()) {
    runtime.pushToast('请先运行 cargo run -p fc-mock-academic-server', 'warning')
    return false
  }
  busy.value = 'server'
  try {
    hostStatus.value = await invoke<HostMockStatus>('start_dev_mock_server', { port: parsedPort.value })
    await fetchStatus()
    return Boolean(hostStatus.value.running)
  } catch (err) {
    runtime.pushToast(errorText(err), 'error')
    return false
  } finally {
    busy.value = ''
  }
}

async function stopServer() {
  if (!isTauri()) return
  busy.value = 'server'
  try {
    hostStatus.value = await invoke<HostMockStatus>('stop_dev_mock_server', { port: parsedPort.value })
    runtime.pushToast('模拟服务已停止', 'info')
    await fetchStatus()
  } catch (err) {
    runtime.pushToast(errorText(err), 'error')
  } finally {
    busy.value = ''
  }
}

async function switchSource(target: 'real' | 'mock') {
  if (switching.value || !runtime.ready) return
  if (snapshot.value?.academic_source === target && mockUrlInput.value.trim() === snapshot.value.mock_base_url) return
  switching.value = true
  try {
    if (target === 'mock' && isTauri() && !online.value) {
      const ok = await startServer()
      if (!ok) return
    }
    const res = await runtime.request<DevSourceSnapshot>('/api/v1/dev/data-source', {
      method: 'PUT',
      body: JSON.stringify({
        academic_source: target,
        mock_base_url: mockUrlInput.value.trim(),
      }),
      signal: AbortSignal.timeout(20000),
    })
    snapshot.value = res
    runtime.pushToast(target === 'mock' ? '已切换为模拟源' : '已切换为实际源', 'success')
    window.setTimeout(() => void fetchStatus(), 500)
  } catch (err) {
    runtime.pushToast(errorText(err), 'error')
  } finally {
    switching.value = false
  }
}

async function resetMockData() {
  busy.value = 'reset'
  try {
    await runtime.request('/api/v1/dev/mock/reset', { method: 'POST' })
    runtime.pushToast('已重置模拟数据', 'success')
    await refreshMockState()
  } catch (err) {
    runtime.pushToast(errorText(err), 'error')
  } finally {
    busy.value = ''
  }
}

async function toggleCourseFull(lesson: FeaturedLesson) {
  const nextCount = lesson.is_full ? Math.max(0, lesson.max_count - 1) : lesson.max_count
  busy.value = `c-${lesson.lesson_id}`
  try {
    await runtime.request(`/api/v1/dev/mock/course/${lesson.lesson_id}/capacity`, {
      method: 'POST',
      body: JSON.stringify({ selected_count: nextCount }),
    })
    runtime.pushToast(`${lesson.course_name}：${nextCount}/${lesson.max_count}`, 'success')
    await refreshMockState()
  } catch (err) {
    runtime.pushToast(errorText(err), 'error')
  } finally {
    busy.value = ''
  }
}

async function toggleLabGroupFull(group: LabGroupRow) {
  const full = group.select_count >= group.max_count
  const nextCount = full ? Math.max(0, group.max_count - 1) : group.max_count
  busy.value = `g-${group.group_id}`
  try {
    await runtime.request(`/api/v1/dev/mock/lab/group/${encodeURIComponent(group.group_id)}/capacity`, {
      method: 'POST',
      body: JSON.stringify({ select_count: nextCount }),
    })
    runtime.pushToast(`${group.name}：${nextCount}/${group.max_count}`, 'success')
    await refreshMockState()
  } catch (err) {
    runtime.pushToast(errorText(err), 'error')
  } finally {
    busy.value = ''
  }
}

async function applyConfig(patch: Record<string, unknown>) {
  busy.value = 'config'
  try {
    await runtime.request('/api/v1/dev/mock/config', {
      method: 'POST',
      body: JSON.stringify(patch),
    })
    runtime.pushToast('已应用', 'success')
    await refreshMockState()
  } catch (err) {
    runtime.pushToast(errorText(err), 'error')
  } finally {
    busy.value = ''
  }
}

watch(() => runtime.ready, (ready) => { if (ready) void fetchStatus() })
onMounted(() => { if (runtime.ready) void fetchStatus() })
</script>

<template>
  <div class="dev-page">
    <div v-if="loadError" class="inline-alert" role="alert">
      <span>{{ loadError }}</span>
      <button type="button" class="btn-ghost" @click="fetchStatus()">重试</button>
    </div>

    <div class="dev-group">
      <div class="dev-row">
        <span class="dev-label">教务数据源</span>
        <div class="segmented">
          <button
            type="button"
            class="segmented-item"
            :class="{ active: !isMock }"
            :disabled="switching || loading"
            @click="switchSource('real')"
          >
            实际源
          </button>
          <button
            type="button"
            class="segmented-item"
            :class="{ active: isMock }"
            :disabled="switching || loading"
            @click="switchSource('mock')"
          >
            模拟源
          </button>
        </div>
      </div>

      <div class="dev-row">
        <div class="dev-meta">
          <span class="dev-label">本地模拟服务</span>
          <span class="dev-state" :class="online ? 'is-online' : 'is-offline'">
            {{ online ? '运行中' : '未启动' }}
          </span>
        </div>
        <div class="dev-actions">
          <button
            v-if="!online"
            type="button"
            class="btn-subtle btn-compact"
            :disabled="busy === 'server'"
            @click="startServer"
          >
            启动
          </button>
          <button
            v-else
            type="button"
            class="btn-subtle btn-compact"
            :disabled="busy === 'reset'"
            @click="resetMockData"
          >
            重置数据
          </button>
        </div>
      </div>
    </div>

    <FcExpander v-if="mockState" title="课程名额">
      <div class="dev-flat-list">
        <div v-for="lesson in mockState.featured_lessons" :key="lesson.lesson_id" class="dev-list-row">
          <span class="dev-item-name">{{ lesson.course_name }}</span>
          <div class="dev-item-right">
            <span class="dev-count" :class="{ full: lesson.is_full }">
              {{ lesson.selected_count }}/{{ lesson.max_count }}
            </span>
            <button
              type="button"
              class="btn-subtle btn-compact"
              :disabled="busy === `c-${lesson.lesson_id}`"
              @click="toggleCourseFull(lesson)"
            >
              {{ lesson.is_full ? '空出 1 位' : '设为满员' }}
            </button>
          </div>
        </div>
      </div>
    </FcExpander>

    <FcExpander v-if="mockState" title="实验分组">
      <div class="dev-flat-list">
        <div v-for="group in mockState.lab_groups" :key="group.group_id" class="dev-list-row">
          <span class="dev-item-name">{{ group.course_name }} · {{ group.name }}</span>
          <div class="dev-item-right">
            <span class="dev-count" :class="{ full: group.select_count >= group.max_count, selected: group.has_select }">
              {{ group.has_select ? '已选 ' : '' }}{{ group.select_count }}/{{ group.max_count }}
            </span>
            <button
              type="button"
              class="btn-subtle btn-compact"
              :disabled="busy === `g-${group.group_id}`"
              @click="toggleLabGroupFull(group)"
            >
              {{ group.select_count >= group.max_count ? '空出 1 位' : '设为满员' }}
            </button>
          </div>
        </div>
      </div>
    </FcExpander>

    <FcExpander title="高级">
      <div class="dev-flat-list">
        <div class="dev-list-row">
          <span class="dev-label">服务地址</span>
          <div class="dev-item-right">
            <input v-model="mockUrlInput" type="text" class="text-input dev-url-input" :disabled="switching">
            <button
              type="button"
              class="btn-subtle btn-compact"
              :disabled="switching"
              @click="switchSource(isMock ? 'mock' : 'real')"
            >
              应用
            </button>
          </div>
        </div>

        <div v-if="mockState" class="dev-list-row">
          <span class="dev-label">网络延迟 (ms)</span>
          <div class="dev-item-right">
            <input
              v-model.number="latencyInput"
              type="number"
              min="0"
              max="5000"
              step="50"
              class="text-input text-input-num"
            >
            <button
              type="button"
              class="btn-subtle btn-compact"
              :disabled="busy === 'config'"
              @click="applyConfig({ latency_ms: latencyInput })"
            >
              应用
            </button>
          </div>
        </div>

        <label v-if="mockState" class="dev-list-row">
          <span class="dev-label">模拟登录过期</span>
          <span class="switch">
            <input
              type="checkbox"
              role="switch"
              :checked="mockState.config.force_auth_expired"
              :disabled="busy === 'config'"
              @change="applyConfig({ force_auth_expired: ($event.target as HTMLInputElement).checked })"
            >
            <span class="switch-track" />
          </span>
        </label>

        <div v-if="hostStatus?.managed" class="dev-list-row">
          <span class="dev-label">本地托管进程</span>
          <button
            type="button"
            class="btn-danger-outline btn-compact"
            :disabled="busy === 'server'"
            @click="stopServer"
          >
            停止服务
          </button>
        </div>
      </div>
    </FcExpander>
  </div>
</template>

<style scoped>
.dev-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.dev-group {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 8px;
}
.dev-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 14px 16px;
}
.dev-row + .dev-row {
  border-top: 1px solid var(--border);
}
.dev-meta {
  display: flex;
  align-items: center;
  gap: 10px;
}
.dev-label {
  font-size: 13.5px;
  color: var(--text);
}
.dev-state {
  font-size: 12.5px;
  color: var(--text-muted);
}
.dev-state.is-online {
  color: var(--green);
}
.dev-actions,
.dev-item-right {
  display: flex;
  align-items: center;
  gap: 10px;
}
.dev-flat-list {
  display: flex;
  flex-direction: column;
}
.dev-list-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 0;
}
.dev-list-row + .dev-list-row {
  border-top: 1px solid var(--border);
}
.dev-item-name {
  font-size: 13px;
  color: var(--text);
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.dev-count {
  font-size: 12.5px;
  font-variant-numeric: tabular-nums;
  color: var(--text-muted);
  white-space: nowrap;
}
.dev-count.full {
  color: var(--amber);
}
.dev-count.selected {
  color: var(--green);
}
.dev-url-input {
  width: 220px;
}
</style>
