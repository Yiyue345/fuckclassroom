<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  FcBadge,
  FcBanner,
  FcButton,
  FcCard,
  FcEmptyState,
  FcProgressBar,
  FcStatCard,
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
  RecentLessonEntry,
  SummarizeResponse,
  TaskSnapshot,
} from './types'
import {
  copyTextToClipboard,
  formatBytes,
  formatDateTime,
  isValidLessonIdentifier,
  parseLessonContextFromUrl,
} from './utils/format'

const RECENT_STORAGE_KEY = 'fc.plugin.ai_summary.recentLessons.v1'

const bridgeMode = ref<BridgeMode>('connecting')
const bridgeError = ref('')
const currentTheme = ref<Theme>('light')
let client: PluginUiClient | null = null
let unsubscribeTheme: (() => void) | undefined

const statusData = ref<AiSummaryStatusResponse | null>(null)
const loadingStatus = ref(false)

const courseId = ref('')
const lessonId = ref('')
const recentLessons = ref<RecentLessonEntry[]>([])

const loadingSummary = ref(false)
const summarizing = ref(false)
const downloading = ref(false)
const copied = ref(false)
let copyResetTimer: number | undefined

const summaryData = ref<LessonSummaryResponse | null>(null)
const summaryNotFound = ref(false)
const viewMode = ref<'rendered' | 'raw'>('rendered')
const submittedTask = ref<TaskSnapshot | null>(null)
const errorNotice = ref('')
const successNotice = ref('')

const isConnected = computed(() => bridgeMode.value === 'connected' && client !== null)

const canQueryLesson = computed(
  () =>
    isConnected.value &&
    isValidLessonIdentifier(courseId.value) &&
    isValidLessonIdentifier(lessonId.value),
)

const canSummarize = computed(
  () => canQueryLesson.value && Boolean(statusData.value?.configured),
)

const summaryContent = computed(() => {
  if (!summaryData.value) return ''
  return summaryData.value.markdown ?? summaryData.value.text ?? ''
})

const summaryStats = computed(() => {
  const content = summaryContent.value
  const lines = content ? content.split(/\r?\n/).length : 0
  return { chars: content.length, lines }
})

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

function validateInputs(): { cid: string; lid: string } | null {
  const cid = courseId.value.trim()
  const lid = lessonId.value.trim()
  if (!isValidLessonIdentifier(cid) || !isValidLessonIdentifier(lid)) {
    errorNotice.value =
      '请输入有效的课程 ID 与课次 ID（仅支持字母、数字、下划线、点号与连字符）。'
    return null
  }
  return { cid, lid }
}

async function loadStatus(): Promise<void> {
  if (!client) return
  loadingStatus.value = true
  try {
    statusData.value = await client.apiFetch<AiSummaryStatusResponse>('status')
  } catch (error) {
    errorNotice.value = extractErrorMessage(error, '读取 AI 服务配置状态失败')
  } finally {
    loadingStatus.value = false
  }
}

async function loadSummary(): Promise<void> {
  if (!client) return
  const ids = validateInputs()
  if (!ids) return

  loadingSummary.value = true
  errorNotice.value = ''
  summaryNotFound.value = false

  try {
    const path = `courses/${encodeURIComponent(ids.cid)}/lessons/${encodeURIComponent(ids.lid)}/summary`
    const data = await client.apiFetch<LessonSummaryResponse>(path)
    summaryData.value = data
    summaryNotFound.value = false
    const label = data.lesson_title
      ? `${data.course_title ? `${data.course_title} · ` : ''}${data.lesson_title}`
      : `${ids.cid} / ${ids.lid}`
    recordRecentLesson(ids.cid, ids.lid, label)
  } catch (error) {
    summaryData.value = null
    if (isNotFoundError(error)) {
      summaryNotFound.value = true
    } else {
      errorNotice.value = extractErrorMessage(error, '读取课次 AI 总结失败')
    }
  } finally {
    loadingSummary.value = false
  }
}

async function triggerSummarize(): Promise<void> {
  if (!client) return
  const ids = validateInputs()
  if (!ids) return

  summarizing.value = true
  errorNotice.value = ''
  successNotice.value = ''

  try {
    const path = `courses/${encodeURIComponent(ids.cid)}/lessons/${encodeURIComponent(ids.lid)}/summarize`
    const response = await client.apiFetch<SummarizeResponse>(path, {
      method: 'POST',
    })
    submittedTask.value = response.task
    successNotice.value = '正在生成总结'
    recordRecentLesson(ids.cid, ids.lid, `${ids.cid} / ${ids.lid}`)
  } catch (error) {
    errorNotice.value = extractErrorMessage(error, '提交 AI 课程总结任务失败')
  } finally {
    summarizing.value = false
  }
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
    anchor.download = `${summaryData.value.lesson_id || 'lesson'}-summary.md`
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
    await loadStatus()
    if (isValidLessonIdentifier(courseId.value) && isValidLessonIdentifier(lessonId.value)) {
      await loadSummary()
    }
  }
})

onBeforeUnmount(() => {
  window.clearTimeout(copyResetTimer)
  unsubscribeTheme?.()
  client?.destroy()
})
</script>

<template>
  <main class="plugin-page">
    <header class="plugin-header">
      <div class="plugin-header__titles">
        <h1 class="plugin-header__title">AI 总结</h1>
      </div>

      <div class="plugin-header__actions">


        <FcButton
          v-if="isConnected"
          size="sm"
          variant="secondary"
          :loading="loadingStatus"
          @click="loadStatus"
        >
          刷新配置状态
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
      title="预览模式">请在桌面应用中打开此功能。</FcBanner>

    <FcBanner v-else-if="bridgeMode === 'error'" tone="danger" title="连接失败">
      {{ bridgeError }}
    </FcBanner>

    <FcBanner
      v-if="statusData && !statusData.configured"
      tone="warning"
      title="AI 服务配置尚未完整"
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
      title="任务已提交"
      dismissible
      @dismiss="successNotice = ''"
    >
      {{ successNotice }}
    </FcBanner>

    <details class="fc-expander"><summary>查看状态</summary>
    <section class="stat-grid" aria-label="AI 服务配置状态">
      <FcStatCard
        label="AI 服务总状态"
        :value="statusData ? (statusData.configured ? '已就绪' : '未完成配置') : '—'"
        :tone="statusData ? (statusData.configured ? 'success' : 'warning') : 'neutral'"
        :hint="
          statusData
            ? statusData.configured
              ? '所有必需参数均已配置，可直接生成总结'
              : '请先完成设置'
            : '等待连接'
        "
      >
        <template v-if="statusData" #badge>
          <FcBadge :tone="statusData.configured ? 'success' : 'warning'" size="sm" dot>
            {{ statusData.configured ? '可用' : '待配置' }}
          </FcBadge>
        </template>
      </FcStatCard>

      <FcStatCard
        label="服务地址 (Base URL)"
        :value="
          statusData
            ? statusData.base_url || (statusData.endpoint_configured ? '已配置' : '未配置')
            : '—'
        "
        :tone="statusData?.endpoint_configured ? 'primary' : 'neutral'"
        :hint="statusData?.endpoint_configured ? 'OpenAI 兼容接口地址有效' : '请在设置中填写服务地址'"
      >
        <template v-if="statusData" #badge>
          <FcBadge :tone="statusData.endpoint_configured ? 'success' : 'warning'" size="sm">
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
        :hint="statusData?.model_configured ? '用于生成结构化课程总结' : '请在设置中指定模型名称'"
      >
        <template v-if="statusData" #badge>
          <FcBadge :tone="statusData.model_configured ? 'success' : 'warning'" size="sm">
            {{ statusData.model_configured ? '已配置' : '缺失' }}
          </FcBadge>
        </template>
      </FcStatCard>

      <FcStatCard
        label="服务密钥"
        :value="statusData ? (statusData.api_key_configured ? '已安全保存' : '未配置') : '—'"
        :tone="statusData?.api_key_configured ? 'success' : 'warning'"
        hint="仅以布尔状态展示，密钥永不返回前端"
      >
        <template v-if="statusData" #badge>
          <FcBadge :tone="statusData.api_key_configured ? 'success' : 'danger'" size="sm" dot>
            {{ statusData.api_key_configured ? '已设置' : '未设置' }}
          </FcBadge>
        </template>
      </FcStatCard>
    </section>
    </details>

    <FcCard
      title="选择课次"
    >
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
          :disabled="!canQueryLesson"
        >
          加载已有总结
        </FcButton>

        <FcButton
          type="button"
          variant="primary"
          :loading="summarizing"
          :disabled="!canSummarize"
          @click="triggerSummarize"
        >
          生成 AI 总结
        </FcButton>
      </form>

      <div v-if="recentLessons.length > 0" class="recent-bar">
        <span class="recent-bar__label">最近访问：</span>
        <button
          v-for="item in recentLessons"
          :key="`${item.courseId}:${item.lessonId}`"
          type="button"
          class="recent-chip"
          @click="selectRecent(item)"
        >
          {{ item.label }}
        </button>
      </div>
    </FcCard>

    <FcCard
      v-if="submittedTask"
      title="最近提交的总结任务"
    >
      <template #actions>
        <FcButton
          size="sm"
          variant="secondary"
          :loading="loadingSummary"
          :disabled="!canQueryLesson"
          @click="loadSummary"
        >
          刷新总结
        </FcButton>
      </template>

      <div class="task-panel">
        <div class="task-panel__top">
          <div class="task-panel__meta">
            <FcBadge :tone="taskTone(submittedTask.status)" dot :pulse="submittedTask.status === 'running'">
              {{ taskStatusLabel(submittedTask.status) }}
            </FcBadge>
            <strong>{{ submittedTask.title || '生成 AI 总结' }}</strong>
            <span class="task-id">#{{ submittedTask.id }}</span>
          </div>
          <span v-if="submittedTask.message" class="plugin-header__subtitle">
            {{ submittedTask.message }}
          </span>
        </div>

        <FcProgressBar
          :value="submittedTask.progress"
          :indeterminate="submittedTask.status === 'queued' && submittedTask.progress === 0"
          :tone="submittedTask.status === 'failed' ? 'danger' : submittedTask.status === 'succeeded' ? 'success' : 'primary'"
          label="当前进度"
          show-percent
        />
      </div>
    </FcCard>

    <FcCard
      :title="summaryData ? `${summaryData.course_title} · ${summaryData.lesson_title}` : 'AI 课程总结阅读器'"
    >
      <template v-if="summaryData" #actions>
        <FcButton
          size="sm"
          variant="ghost"
          :loading="loadingSummary"
          @click="loadSummary"
        >
          刷新
        </FcButton>
      </template>

      <div v-if="summaryData" class="reader-shell">
        <div class="reader-toolbar">
          <div class="reader-meta">
            <FcBadge tone="primary" size="sm">summary.md</FcBadge>
            <FcBadge tone="neutral" size="sm">{{ formatBytes(summaryData.size_bytes) }}</FcBadge>
            <FcBadge tone="neutral" size="sm">更新于 {{ formatDateTime(summaryData.modified_at) }}</FcBadge>
            <FcBadge tone="neutral" size="sm">{{ summaryStats.chars }} 字符 · {{ summaryStats.lines }} 行</FcBadge>
          </div>

          <div class="reader-actions">
            <FcButton
              size="sm"
              variant="ghost"
              @click="viewMode = viewMode === 'rendered' ? 'raw' : 'rendered'"
            >
              {{ viewMode === 'rendered' ? '查看源码' : '阅读视图' }}
            </FcButton>

            <FcButton
              size="sm"
              variant="secondary"
              :disabled="!summaryContent"
              @click="copySummary"
            >
              {{ copied ? '已复制到剪贴板' : '复制总结' }}
            </FcButton>

            <FcButton
              size="sm"
              variant="primary"
              :loading="downloading"
              :disabled="!isConnected"
              @click="downloadSummary"
            >
              下载 Markdown
            </FcButton>
          </div>
        </div>

        <div class="reader-content">
          <SafeMarkdown v-if="viewMode === 'rendered'" :source="summaryContent" />
          <pre v-else class="raw-viewer">{{ summaryContent }}</pre>
        </div>
      </div>

      <FcEmptyState
        v-else-if="summaryNotFound"
        title="该课次尚未生成 AI 总结"
        description="如果该课次已完成文字提取（已存在 combined.md），可直接点击下方按钮立即生成课程总结。"
      >
        <template #action>
          <FcButton
            variant="primary"
            :loading="summarizing"
            :disabled="!canSummarize"
            @click="triggerSummarize"
          >
            立即生成 AI 总结
          </FcButton>
        </template>
      </FcEmptyState>

      <FcEmptyState
        v-else
        title="等待选择课次"
        description="请输入课程 ID 与课次 ID，点击「加载已有总结」或「生成 AI 总结」。"
      />
    </FcCard>
  </main>
</template>
