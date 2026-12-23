<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  FcBadge,
  FcBanner,
  FcButton,
  FcEmptyState,
  FcProgressBar,
  FcSearchInput,
  FcStatCard,
  FcTabs,
  type FcTabItem,
  type FcTone,
} from '@fuckclassroom/ui-kit'
import type { PluginUiClient, Theme } from '@fuckclassroom/plugin-ui-sdk'
import SafeMarkdown from './components/SafeMarkdown.vue'
import {
  applyThemeSmoothly,
  connectPluginBridge,
  extractErrorMessage,
  isNotFoundError,
  type BridgeMode,
} from './bridge'
import type {
  AiSummaryStatusResponse,
  LessonSummaryResponse,
  LocalLessonItem,
  LocalLessonsResponse,
  RecentLessonEntry,
  SummarizeResponse,
  TaskSnapshot,
  TaskStatusResponse,
} from './types'
import {
  copyTextToClipboard,
  formatBytes,
  formatDateTime,
  isValidLessonIdentifier,
  parseLessonContextFromUrl,
} from './utils/format'

const RECENT_STORAGE_KEY = 'fc.plugin.ai_summary.recentLessons.v1'

interface LessonTarget {
  courseId?: string | null
  lessonId?: string | null
  relativeDir?: string | null
  label?: string
}

const bridgeMode = ref<BridgeMode>('connecting')
const bridgeError = ref('')
const currentTheme = ref<Theme>('light')
let client: PluginUiClient | null = null
let unsubscribeTheme: (() => void) | undefined

const statusData = ref<AiSummaryStatusResponse | null>(null)
const loadingStatus = ref(false)

// Workspace tabs: local browser (default) vs manual ID lookup
const activeTab = ref<'local' | 'manual'>('local')

// Local lessons browser state
const localLessons = ref<LocalLessonItem[]>([])
const loadingLessons = ref(false)
const courseFilter = ref('')
const searchQuery = ref('')
const statusFilter = ref<'all' | 'pending' | 'summarized'>('all')
const activeLessonKey = ref('')
const activeTarget = ref<LessonTarget | null>(null)

// Manual lookup state
const courseId = ref('')
const lessonId = ref('')
const recentLessons = ref<RecentLessonEntry[]>([])

const loadingSummary = ref(false)
const summarizingKey = ref('')
const downloading = ref(false)
const copied = ref(false)
let copyResetTimer: number | undefined
let taskPollTimer: number | undefined
let pollingTarget: LessonTarget | null = null

const summaryData = ref<LessonSummaryResponse | null>(null)
const summaryNotFound = ref(false)
const viewMode = ref<'rendered' | 'raw'>('rendered')
const submittedTask = ref<TaskSnapshot | null>(null)
const errorNotice = ref('')
const successNotice = ref('')
const readerEl = ref<HTMLElement | null>(null)

const isConnected = computed(() => bridgeMode.value === 'connected' && client !== null)
const isAiConfigured = computed(() => Boolean(statusData.value?.configured))
const isTaskActive = computed(() => {
  const s = submittedTask.value?.status
  return s === 'queued' || s === 'running'
})

const workspaceTabs = computed<FcTabItem[]>(() => [
  {
    id: 'local',
    label: '本地课次',
    badge: localLessons.value.length > 0 ? localLessons.value.length : undefined,
  },
  { id: 'manual', label: '按编号查找' },
])

const courseOptions = computed(() => {
  const names = new Set<string>()
  for (const item of localLessons.value) {
    if (item.course_title) names.add(item.course_title)
  }
  return Array.from(names).sort((a, b) => a.localeCompare(b, 'zh-CN'))
})

const statusCounts = computed(() => {
  let summarized = 0
  let pending = 0
  for (const item of localLessons.value) {
    if (item.has_summary) summarized += 1
    else pending += 1
  }
  return { all: localLessons.value.length, pending, summarized }
})

const filteredLessons = computed(() => {
  const course = courseFilter.value
  const term = searchQuery.value.trim().toLowerCase()
  const filter = statusFilter.value

  return localLessons.value.filter((item) => {
    if (course && item.course_title !== course) return false
    if (filter === 'summarized' && !item.has_summary) return false
    if (filter === 'pending' && item.has_summary) return false
    if (!term) return true
    return [item.course_title, item.lesson_title, item.course_id ?? '', item.lesson_id ?? '']
      .join(' ')
      .toLowerCase()
      .includes(term)
  })
})

const canQueryManual = computed(
  () =>
    isConnected.value &&
    isValidLessonIdentifier(courseId.value) &&
    isValidLessonIdentifier(lessonId.value),
)

const canSummarizeManual = computed(
  () => canQueryManual.value && isAiConfigured.value && !isTaskActive.value,
)

const canSummarizeCurrent = computed(() => {
  if (!isConnected.value || !isAiConfigured.value || isTaskActive.value) return false
  const target = activeTarget.value
  if (target?.courseId && target?.lessonId) return true
  if (target?.relativeDir) return true
  return canQueryManual.value
})

const summaryContent = computed(() => {
  if (!summaryData.value) return ''
  return summaryData.value.markdown ?? summaryData.value.text ?? ''
})

const summaryStats = computed(() => {
  const content = summaryContent.value
  const lines = content ? content.split(/\r?\n/).length : 0
  return { chars: content.length, lines }
})

function lessonKeyOf(item: LocalLessonItem): string {
  return item.relative_dir || `${item.course_id ?? ''}:${item.lesson_id ?? ''}`
}

function loadRecentLessons(): void {
  try {
    const raw = window.sessionStorage.getItem(RECENT_STORAGE_KEY)
    if (!raw) return
    const parsed = JSON.parse(raw)
    if (Array.isArray(parsed)) {
      recentLessons.value = parsed.slice(0, 6)
    }
  } catch {
    // Ignore storage failures
  }
}

function recordRecentLesson(cid: string, lid: string, label: string): void {
  if (!cid || !lid) return
  const entry: RecentLessonEntry = { courseId: cid, lessonId: lid, label }
  const next = [
    entry,
    ...recentLessons.value.filter(
      (item) => !(item.courseId === cid && item.lessonId === lid),
    ),
  ].slice(0, 6)
  recentLessons.value = next
  try {
    window.sessionStorage.setItem(RECENT_STORAGE_KEY, JSON.stringify(next))
  } catch {
    // Ignore storage failures
  }
}

function validateManualInputs(): { cid: string; lid: string } | null {
  const cid = courseId.value.trim()
  const lid = lessonId.value.trim()
  if (!isValidLessonIdentifier(cid) || !isValidLessonIdentifier(lid)) {
    errorNotice.value =
      '请输入有效的课程编号与课次编号（仅支持字母、数字、下划线、点号与连字符）。'
    return null
  }
  return { cid, lid }
}

function stopTaskPolling(): void {
  if (taskPollTimer !== undefined) {
    window.clearTimeout(taskPollTimer)
    taskPollTimer = undefined
  }
  pollingTarget = null
}

async function pollTaskUntilDone(taskId: string, target: LessonTarget): Promise<void> {
  if (!client) return
  pollingTarget = target
  try {
    const res = await client.apiFetch<TaskStatusResponse>(
      `tasks/${encodeURIComponent(taskId)}`,
    )
    const task = res.task
    submittedTask.value = task

    if (task.status === 'succeeded') {
      stopTaskPolling()
      summarizingKey.value = ''
      successNotice.value = '总结已生成'
      await loadLocalLessons()
      await loadSummaryForTarget(target, { scroll: true })
      return
    }
    if (task.status === 'failed') {
      stopTaskPolling()
      summarizingKey.value = ''
      errorNotice.value = task.error || task.message || '生成总结失败'
      return
    }
    if (task.status === 'cancelled') {
      stopTaskPolling()
      summarizingKey.value = ''
      return
    }
    taskPollTimer = window.setTimeout(() => {
      void pollTaskUntilDone(taskId, target)
    }, 1200)
  } catch (error) {
    stopTaskPolling()
    summarizingKey.value = ''
    errorNotice.value = extractErrorMessage(error, '获取总结进度失败')
  }
}

async function loadStatus(): Promise<void> {
  if (!client) return
  loadingStatus.value = true
  try {
    statusData.value = await client.apiFetch<AiSummaryStatusResponse>('status')
  } catch (error) {
    errorNotice.value = extractErrorMessage(error, '读取 AI 服务状态失败')
  } finally {
    loadingStatus.value = false
  }
}

async function loadLocalLessons(): Promise<void> {
  if (!client) return
  loadingLessons.value = true
  try {
    const res = await client.apiFetch<LocalLessonsResponse>('lessons')
    localLessons.value = res.lessons ?? []
  } catch (error) {
    errorNotice.value = extractErrorMessage(error, '读取本地课次失败')
  } finally {
    loadingLessons.value = false
  }
}

async function refreshAll(): Promise<void> {
  await Promise.all([loadStatus(), loadLocalLessons()])
}

async function loadSummaryForTarget(
  target: LessonTarget,
  options: { scroll?: boolean } = {},
): Promise<void> {
  if (!client) return
  const cid = target.courseId?.trim() || ''
  const lid = target.lessonId?.trim() || ''
  const relDir = target.relativeDir?.trim() || ''
  if (!(cid && lid) && !relDir) return

  activeTarget.value = {
    courseId: cid || null,
    lessonId: lid || null,
    relativeDir: relDir || null,
    label: target.label,
  }
  if (relDir) activeLessonKey.value = relDir
  if (cid && lid) {
    courseId.value = cid
    lessonId.value = lid
  }

  loadingSummary.value = true
  errorNotice.value = ''
  summaryNotFound.value = false

  try {
    let data: LessonSummaryResponse
    if (cid && lid) {
      const path = `courses/${encodeURIComponent(cid)}/lessons/${encodeURIComponent(lid)}/summary`
      try {
        data = await client.apiFetch<LessonSummaryResponse>(path)
      } catch (primaryError) {
        if (!isNotFoundError(primaryError) && relDir) {
          data = await client.apiFetch<LessonSummaryResponse>(
            `local/summary?relative_dir=${encodeURIComponent(relDir)}`,
          )
        } else {
          throw primaryError
        }
      }
    } else {
      data = await client.apiFetch<LessonSummaryResponse>(
        `local/summary?relative_dir=${encodeURIComponent(relDir)}`,
      )
    }

    summaryData.value = data
    summaryNotFound.value = false
    if (data.course_id && data.lesson_id) {
      const label = data.lesson_title
        ? `${data.course_title ? `${data.course_title} · ` : ''}${data.lesson_title}`
        : `${data.course_id} / ${data.lesson_id}`
      recordRecentLesson(data.course_id, data.lesson_id, label)
    }
    if (options.scroll && readerEl.value) {
      readerEl.value.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }
  } catch (error) {
    summaryData.value = null
    if (isNotFoundError(error)) {
      summaryNotFound.value = true
    } else {
      errorNotice.value = extractErrorMessage(error, '读取总结失败')
    }
  } finally {
    loadingSummary.value = false
  }
}

async function loadSummary(): Promise<void> {
  const ids = validateManualInputs()
  if (!ids) return
  await loadSummaryForTarget({ courseId: ids.cid, lessonId: ids.lid }, { scroll: true })
}

async function reloadCurrentSummary(): Promise<void> {
  if (activeTarget.value) {
    await loadSummaryForTarget(activeTarget.value)
  } else if (canQueryManual.value) {
    await loadSummary()
  }
}

async function startSummarizeForTarget(target: LessonTarget, key: string): Promise<void> {
  if (!client || isTaskActive.value) return
  const cid = target.courseId?.trim() || ''
  const lid = target.lessonId?.trim() || ''
  const relDir = target.relativeDir?.trim() || ''
  if (!(cid && lid) && !relDir) return

  activeTarget.value = {
    courseId: cid || null,
    lessonId: lid || null,
    relativeDir: relDir || null,
    label: target.label,
  }
  if (relDir) activeLessonKey.value = relDir
  if (cid && lid) {
    courseId.value = cid
    lessonId.value = lid
  }

  stopTaskPolling()
  summarizingKey.value = key
  errorNotice.value = ''
  successNotice.value = ''

  try {
    let response: SummarizeResponse
    if (cid && lid) {
      const path = `courses/${encodeURIComponent(cid)}/lessons/${encodeURIComponent(lid)}/summarize`
      try {
        response = await client.apiFetch<SummarizeResponse>(path, { method: 'POST' })
      } catch (primaryError) {
        if (relDir) {
          response = await client.apiFetch<SummarizeResponse>('local/summarize', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ relative_dir: relDir }),
          })
        } else {
          throw primaryError
        }
      }
      recordRecentLesson(cid, lid, target.label || `${cid} / ${lid}`)
    } else {
      response = await client.apiFetch<SummarizeResponse>('local/summarize', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ relative_dir: relDir }),
      })
    }

    submittedTask.value = response.task
    if (response.task?.id) {
      void pollTaskUntilDone(response.task.id, activeTarget.value)
    } else {
      summarizingKey.value = ''
    }
  } catch (error) {
    summarizingKey.value = ''
    errorNotice.value = extractErrorMessage(error, '提交总结任务失败')
  }
}

async function triggerSummarizeManual(): Promise<void> {
  const ids = validateManualInputs()
  if (!ids) return
  await startSummarizeForTarget({ courseId: ids.cid, lessonId: ids.lid }, 'manual')
}

async function triggerSummarizeCurrent(): Promise<void> {
  if (activeTarget.value) {
    await startSummarizeForTarget(
      activeTarget.value,
      activeTarget.value.relativeDir || 'current',
    )
    return
  }
  await triggerSummarizeManual()
}

function viewLocalLesson(item: LocalLessonItem): void {
  void loadSummaryForTarget(
    {
      courseId: item.course_id,
      lessonId: item.lesson_id,
      relativeDir: item.relative_dir,
      label: `${item.course_title} · ${item.lesson_title}`,
    },
    { scroll: true },
  )
}

function summarizeLocalLesson(item: LocalLessonItem): void {
  void startSummarizeForTarget(
    {
      courseId: item.course_id,
      lessonId: item.lesson_id,
      relativeDir: item.relative_dir,
      label: `${item.course_title} · ${item.lesson_title}`,
    },
    lessonKeyOf(item),
  )
}

function clearLocalFilters(): void {
  courseFilter.value = ''
  searchQuery.value = ''
  statusFilter.value = 'all'
}

async function copySummary(): Promise<void> {
  if (!summaryContent.value) return
  const ok = await copyTextToClipboard(summaryContent.value)
  if (ok) {
    copied.value = true
    window.clearTimeout(copyResetTimer)
    copyResetTimer = window.setTimeout(() => {
      copied.value = false
    }, 2000)
  } else {
    errorNotice.value = '复制失败，请手动选中文本复制。'
  }
}

async function downloadSummary(): Promise<void> {
  if (!client || !summaryData.value) return
  downloading.value = true
  errorNotice.value = ''

  try {
    const signed = await client.signMedia({
      root: 'outputs',
      path: summaryData.value.relative_path,
      purpose: 'download',
    })
    const anchor = document.createElement('a')
    anchor.href = signed.fullUrl
    anchor.download = `${summaryData.value.lesson_id || summaryData.value.lesson_title || 'lesson'}-summary.md`
    anchor.rel = 'noopener'
    document.body.appendChild(anchor)
    anchor.click()
    document.body.removeChild(anchor)
  } catch (error) {
    errorNotice.value = extractErrorMessage(error, '生成下载链接失败')
  } finally {
    downloading.value = false
  }
}

function selectRecent(entry: RecentLessonEntry): void {
  courseId.value = entry.courseId
  lessonId.value = entry.lessonId
  if (isConnected.value) {
    void loadSummary()
  }
}

function togglePreviewTheme(): void {
  const next: Theme = currentTheme.value === 'dark' ? 'light' : 'dark'
  currentTheme.value = next
  applyThemeSmoothly(next)
}

function taskTone(status: string): FcTone {
  switch (status) {
    case 'succeeded':
    case 'completed':
      return 'success'
    case 'failed':
    case 'error':
      return 'danger'
    case 'cancelled':
      return 'warning'
    default:
      return 'primary'
  }
}

function taskStatusLabel(status: string): string {
  switch (status) {
    case 'queued':
      return '排队中'
    case 'running':
      return '生成中'
    case 'succeeded':
    case 'completed':
      return '已完成'
    case 'failed':
    case 'error':
      return '生成失败'
    case 'cancelled':
      return '已取消'
    default:
      return status
  }
}

function lessonStatusMeta(item: LocalLessonItem): { tone: FcTone; label: string } {
  if (item.has_summary) return { tone: 'success', label: '已总结' }
  if (item.can_summarize) return { tone: 'warning', label: '待总结' }
  return { tone: 'neutral', label: '缺转写' }
}

onMounted(async () => {
  loadRecentLessons()
  const ctx = parseLessonContextFromUrl()
  if (ctx.courseId) courseId.value = ctx.courseId
  if (ctx.lessonId) lessonId.value = ctx.lessonId

  const handle = await connectPluginBridge('ai_summary', (config) => {
    currentTheme.value = config.theme
  })
  client = handle.client
  bridgeMode.value = handle.mode
  bridgeError.value = handle.errorMessage
  currentTheme.value = handle.theme
  unsubscribeTheme = handle.unsubscribeTheme

  if (handle.mode === 'connected') {
    await refreshAll()
    if (isValidLessonIdentifier(courseId.value) && isValidLessonIdentifier(lessonId.value)) {
      const matched = localLessons.value.find(
        (item) => item.course_id === courseId.value && item.lesson_id === lessonId.value,
      )
      await loadSummaryForTarget({
        courseId: courseId.value,
        lessonId: lessonId.value,
        relativeDir: matched?.relative_dir ?? null,
      })
    }
  }
})

onBeforeUnmount(() => {
  stopTaskPolling()
  window.clearTimeout(copyResetTimer)
  unsubscribeTheme?.()
  client?.destroy()
})
</script>

<template>
  <main class="plugin-page ai-summary-page" data-fc-tag="dot">
    <header class="plugin-header">
      <div class="plugin-header__titles">
        <h1 class="plugin-header__title">AI 总结</h1>
      </div>

      <div class="plugin-header__actions">
        <FcButton
          v-if="isConnected"
          size="sm"
          variant="secondary"
          :loading="loadingStatus || loadingLessons"
          @click="refreshAll"
        >
          刷新
        </FcButton>

        <FcButton
          v-if="bridgeMode === 'standalone'"
          size="sm"
          variant="ghost"
          @click="togglePreviewTheme"
        >
          切换{{ currentTheme === 'dark' ? '浅色' : '深色' }}预览
        </FcButton>
      </div>
    </header>

    <FcBanner
      v-if="bridgeMode === 'standalone'"
      tone="info"
      title="预览模式"
    >
      请在桌面应用中打开此功能。
    </FcBanner>

    <FcBanner v-else-if="bridgeMode === 'error'" tone="danger" title="连接失败">
      {{ bridgeError }}
    </FcBanner>

    <FcBanner
      v-if="statusData && !statusData.configured"
      tone="warning"
      title="AI 服务未配置完整"
    >
      请先在设置中填写 AI 服务地址、模型和密钥。
    </FcBanner>

    <FcBanner
      v-if="errorNotice"
      tone="danger"
      title="操作失败"
      dismissible
      @dismiss="errorNotice = ''"
    >
      {{ errorNotice }}
    </FcBanner>

    <FcBanner
      v-if="successNotice"
      tone="success"
      :title="successNotice"
      dismissible
      @dismiss="successNotice = ''"
    />

    <!-- 1. 服务配置概览 (1col + flat + dot) -->
    <section class="ai-flat-section" aria-label="AI 服务状态">
      <div class="stat-grid">
        <FcStatCard
          label="服务状态"
          :value="statusData ? (statusData.configured ? '已就绪' : '待配置') : '—'"
          :tone="statusData ? (statusData.configured ? 'success' : 'warning') : 'neutral'"
        >
          <template v-if="statusData" #badge>
            <FcBadge :tone="statusData.configured ? 'success' : 'warning'" size="sm" dot>
              {{ statusData.configured ? '可用' : '待配置' }}
            </FcBadge>
          </template>
        </FcStatCard>

        <FcStatCard
          label="服务地址"
          :value="
            statusData
              ? statusData.base_url || (statusData.endpoint_configured ? '已配置' : '未配置')
              : '—'
          "
          :tone="statusData?.endpoint_configured ? 'primary' : 'neutral'"
        >
          <template v-if="statusData" #badge>
            <FcBadge :tone="statusData.endpoint_configured ? 'success' : 'warning'" size="sm" dot>
              {{ statusData.endpoint_configured ? '已配置' : '缺失' }}
            </FcBadge>
          </template>
        </FcStatCard>

        <FcStatCard
          label="总结模型"
          :value="
            statusData
              ? statusData.model || (statusData.model_configured ? '已配置' : '未配置')
              : '—'
          "
          :tone="statusData?.model_configured ? 'primary' : 'neutral'"
        >
          <template v-if="statusData" #badge>
            <FcBadge :tone="statusData.model_configured ? 'success' : 'warning'" size="sm" dot>
              {{ statusData.model_configured ? '已配置' : '缺失' }}
            </FcBadge>
          </template>
        </FcStatCard>

        <FcStatCard
          label="服务密钥"
          :value="statusData ? (statusData.api_key_configured ? '已保存' : '未配置') : '—'"
          :tone="statusData?.api_key_configured ? 'success' : 'warning'"
        >
          <template v-if="statusData" #badge>
            <FcBadge :tone="statusData.api_key_configured ? 'success' : 'danger'" size="sm" dot>
              {{ statusData.api_key_configured ? '已设置' : '未设置' }}
            </FcBadge>
          </template>
        </FcStatCard>
      </div>
    </section>

    <!-- 2. 课次浏览与查找 (underline tabs, flat list) -->
    <section class="ai-flat-section ai-browser-section" aria-label="选择课次">
      <FcTabs
        v-model="activeTab"
        :items="workspaceTabs"
        variant="underline"
        aria-label="选课方式切换"
      />

      <!-- Tab 1: 本地课次 -->
      <div v-if="activeTab === 'local'" class="local-browser">
        <div class="local-toolbar">
          <select
            v-model="courseFilter"
            class="field__select"
            aria-label="按课程筛选"
            :disabled="!isConnected || courseOptions.length === 0"
          >
            <option value="">全部课程</option>
            <option v-for="name in courseOptions" :key="name" :value="name">
              {{ name }}
            </option>
          </select>

          <div class="local-search-wrap">
            <FcSearchInput
              v-model="searchQuery"
              placeholder="搜索课程或课次"
              :debounce="150"
              :disabled="!isConnected"
            />
          </div>

          <div class="status-filter" role="group" aria-label="按总结状态筛选">
            <button
              type="button"
              class="status-filter__btn"
              :class="{ 'status-filter__btn--active': statusFilter === 'all' }"
              @click="statusFilter = 'all'"
            >
              全部 <span class="fc-tabular">{{ statusCounts.all }}</span>
            </button>
            <button
              type="button"
              class="status-filter__btn"
              :class="{ 'status-filter__btn--active': statusFilter === 'pending' }"
              @click="statusFilter = 'pending'"
            >
              未总结 <span class="fc-tabular">{{ statusCounts.pending }}</span>
            </button>
            <button
              type="button"
              class="status-filter__btn"
              :class="{ 'status-filter__btn--active': statusFilter === 'summarized' }"
              @click="statusFilter = 'summarized'"
            >
              已总结 <span class="fc-tabular">{{ statusCounts.summarized }}</span>
            </button>
          </div>
        </div>

        <FcEmptyState
          v-if="!loadingLessons && localLessons.length === 0"
          title="暂无本地课次"
          description="完成课程文字提取后，课次会自动出现在这里。"
          compact
        />

        <FcEmptyState
          v-else-if="!loadingLessons && filteredLessons.length === 0"
          title="没有匹配的课次"
          compact
        >
          <template #action>
            <FcButton size="sm" variant="secondary" @click="clearLocalFilters">
              清空筛选
            </FcButton>
          </template>
        </FcEmptyState>

        <div v-else class="lesson-list" role="list">
          <div
            v-for="item in filteredLessons"
            :key="lessonKeyOf(item)"
            class="lesson-row"
            :class="{ 'lesson-row--active': activeLessonKey === lessonKeyOf(item) }"
            role="listitem"
          >
            <div class="lesson-row__main">
              <div class="lesson-row__title">
                <span class="lesson-row__course">{{ item.course_title }}</span>
                <span class="lesson-row__sep">·</span>
                <span class="lesson-row__name">{{ item.lesson_title }}</span>
              </div>
              <div class="lesson-row__meta">
                <span v-if="item.modified_at">{{ formatDateTime(item.modified_at) }}</span>
                <span v-if="item.has_combined">含合并文本</span>
                <span v-else-if="item.has_transcript">含转写文本</span>
                <span v-if="!item.course_id">离线目录</span>
              </div>
            </div>

            <div class="lesson-row__status">
              <FcBadge :tone="lessonStatusMeta(item).tone" size="sm" dot>
                {{ lessonStatusMeta(item).label }}
              </FcBadge>
            </div>

            <div class="lesson-row__actions">
              <template v-if="item.has_summary">
                <FcButton
                  size="sm"
                  variant="secondary"
                  :loading="loadingSummary && activeLessonKey === lessonKeyOf(item)"
                  :disabled="!isConnected"
                  @click="viewLocalLesson(item)"
                >
                  查看总结
                </FcButton>
                <FcButton
                  v-if="item.can_summarize"
                  size="sm"
                  variant="ghost"
                  :loading="summarizingKey === lessonKeyOf(item)"
                  :disabled="!isConnected || !isAiConfigured || isTaskActive"
                  @click="summarizeLocalLesson(item)"
                >
                  重新生成
                </FcButton>
              </template>
              <FcButton
                v-else-if="item.can_summarize"
                size="sm"
                variant="primary"
                :loading="summarizingKey === lessonKeyOf(item)"
                :disabled="!isConnected || !isAiConfigured || isTaskActive"
                @click="summarizeLocalLesson(item)"
              >
                生成总结
              </FcButton>
              <span v-else class="lesson-row__unavailable">缺转写文本</span>
            </div>
          </div>
        </div>
      </div>

      <!-- Tab 2: 按编号查找 -->
      <div v-else class="manual-lookup">
        <form class="lesson-form" @submit.prevent="loadSummary">
          <label class="field">
            <span class="field__label">课程编号</span>
            <input
              v-model="courseId"
              class="field__input"
              type="text"
              placeholder="例如：course_2026_01"
              autocomplete="off"
            />
          </label>

          <label class="field">
            <span class="field__label">课次编号</span>
            <input
              v-model="lessonId"
              class="field__input"
              type="text"
              placeholder="例如：lesson_03"
              autocomplete="off"
            />
          </label>

          <FcButton
            type="submit"
            variant="secondary"
            :loading="loadingSummary"
            :disabled="!canQueryManual"
          >
            查看总结
          </FcButton>

          <FcButton
            type="button"
            variant="primary"
            :loading="summarizingKey === 'manual'"
            :disabled="!canSummarizeManual"
            @click="triggerSummarizeManual"
          >
            生成总结
          </FcButton>
        </form>

        <div v-if="recentLessons.length > 0" class="recent-bar">
          <span class="recent-bar__label">最近访问：</span>
          <button
            v-for="item in recentLessons"
            :key="`${item.courseId}:${item.lessonId}`"
            type="button"
            class="recent-link"
            @click="selectRecent(item)"
          >
            {{ item.label }}
          </button>
        </div>
      </div>
    </section>

    <!-- 3. 当前总结任务进度 -->
    <section v-if="submittedTask" class="ai-flat-section task-panel" aria-label="总结任务进度">
      <div class="task-panel__top">
        <div class="task-panel__meta">
          <FcBadge :tone="taskTone(submittedTask.status)" dot :pulse="isTaskActive">
            {{ taskStatusLabel(submittedTask.status) }}
          </FcBadge>
          <strong>{{ submittedTask.title || '生成 AI 总结' }}</strong>
        </div>
        <div class="task-panel__right">
          <span v-if="submittedTask.message" class="plugin-header__subtitle">
            {{ submittedTask.message }}
          </span>
          <FcButton
            v-if="!isTaskActive"
            size="sm"
            variant="ghost"
            @click="submittedTask = null"
          >
            收起
          </FcButton>
        </div>
      </div>

      <FcProgressBar
        :value="submittedTask.progress"
        :indeterminate="submittedTask.status === 'queued' && submittedTask.progress === 0"
        :tone="submittedTask.status === 'failed' ? 'danger' : submittedTask.status === 'succeeded' ? 'success' : 'primary'"
        show-percent
      />
    </section>

    <!-- 4. 总结阅读器 -->
    <section ref="readerEl" class="ai-flat-section reader-section" aria-label="总结阅读器">
      <div class="section-head">
        <h2 class="section-head__title">
          {{ summaryData ? `${summaryData.course_title} · ${summaryData.lesson_title}` : '总结阅读' }}
        </h2>
        <div v-if="summaryData" class="reader-actions">
          <FcButton
            size="sm"
            variant="ghost"
            @click="viewMode = viewMode === 'rendered' ? 'raw' : 'rendered'"
          >
            {{ viewMode === 'rendered' ? '源码' : '阅读' }}
          </FcButton>
          <FcButton
            size="sm"
            variant="secondary"
            :disabled="!summaryContent"
            @click="copySummary"
          >
            {{ copied ? '已复制' : '复制' }}
          </FcButton>
          <FcButton
            size="sm"
            variant="primary"
            :loading="downloading"
            :disabled="!isConnected"
            @click="downloadSummary"
          >
            下载
          </FcButton>
          <FcButton
            size="sm"
            variant="ghost"
            :loading="loadingSummary"
            @click="reloadCurrentSummary"
          >
            刷新
          </FcButton>
        </div>
      </div>

      <div v-if="summaryData" class="reader-shell">
        <div class="reader-meta-line">
          <span>summary.md</span>
          <span>{{ formatBytes(summaryData.size_bytes) }}</span>
          <span>更新于 {{ formatDateTime(summaryData.modified_at) }}</span>
          <span class="fc-tabular">{{ summaryStats.chars }} 字 · {{ summaryStats.lines }} 行</span>
        </div>

        <div class="reader-content">
          <SafeMarkdown v-if="viewMode === 'rendered'" :source="summaryContent" />
          <pre v-else class="raw-viewer">{{ summaryContent }}</pre>
        </div>
      </div>

      <FcEmptyState
        v-else-if="summaryNotFound"
        title="该课次尚未生成总结"
        compact
      >
        <template #action>
          <FcButton
            variant="primary"
            :loading="Boolean(summarizingKey)"
            :disabled="!canSummarizeCurrent"
            @click="triggerSummarizeCurrent"
          >
            立即生成总结
          </FcButton>
        </template>
      </FcEmptyState>

      <FcEmptyState
        v-else
        title="选择一个课次查看或生成总结"
        compact
      />
    </section>
  </main>
</template>
