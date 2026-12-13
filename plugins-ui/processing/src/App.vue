<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  FcBadge,
  FcBanner,
  FcButton,
  FcCard,
  FcEmptyState,
  FcProgressBar,
  FcSwitch,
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
  type BridgeMode,
} from './bridge'
import type {
  ExtractResponse,
  LessonOutputsResponse,
  OutputRecord,
  RecentLessonEntry,
  TaskSnapshot,
} from './types'
import {
  copyTextToClipboard,
  formatBytes,
  formatDateTime,
  isValidLessonIdentifier,
  parseLessonContextFromUrl,
} from './utils/format'

const RECENT_STORAGE_KEY = 'fc.plugin.processing.recentLessons.v1'

const DOC_ORDER = [
  'transcript.md',
  'ppt_ocr.md',
  'ocr.md',
  'combined.md',
  'summary.md',
  'local_transcript.txt',
] as const

const DOC_LABELS: Record<string, string> = {
  'transcript.md': '语音转写',
  'ppt_ocr.md': '课件 OCR',
  'ocr.md': '课件 OCR',
  'combined.md': '合并全文',
  'summary.md': 'AI 总结',
  'local_transcript.txt': '原始文本',
}

const bridgeMode = ref<BridgeMode>('connecting')
const bridgeError = ref('')
const currentTheme = ref<Theme>('light')
let client: PluginUiClient | null = null
let unsubscribeTheme: (() => void) | undefined

const courseId = ref('')
const lessonId = ref('')
const runOcr = ref(true)
const recentLessons = ref<RecentLessonEntry[]>([])

const loadingOutputs = ref(false)
const extracting = ref(false)
const summarizing = ref(false)
const downloading = ref(false)
const copiedFilename = ref('')
let copyResetTimer: number | undefined

const outputsData = ref<LessonOutputsResponse | null>(null)
const activeDocKey = ref('')
const viewMode = ref<'rendered' | 'raw'>('rendered')
const submittedTask = ref<TaskSnapshot | null>(null)
const errorNotice = ref('')
const successNotice = ref('')

const isConnected = computed(() => bridgeMode.value === 'connected' && client !== null)

const canSubmitLesson = computed(
  () =>
    isConnected.value &&
    isValidLessonIdentifier(courseId.value) &&
    isValidLessonIdentifier(lessonId.value),
)

const orderedDocKeys = computed<string[]>(() => {
  const outputs = outputsData.value?.outputs
  if (!outputs) return []
  const keys = Object.keys(outputs)
  const prioritized = DOC_ORDER.filter((name) => name in outputs)
  const extras = keys.filter((name) => !(DOC_ORDER as readonly string[]).includes(name)).sort()
  return [...prioritized, ...extras]
})

const docTabs = computed<FcTabItem[]>(() => {
  const outputs = outputsData.value?.outputs ?? {}
  return orderedDocKeys.value.map((filename) => {
    const rec = outputs[filename]
    return {
      id: filename,
      label: DOC_LABELS[filename] ?? filename,
      badge: rec ? formatBytes(rec.size_bytes) : undefined,
    }
  })
})

const activeRecord = computed<OutputRecord | null>(() => {
  if (!outputsData.value || !activeDocKey.value) return null
  return outputsData.value.outputs[activeDocKey.value] ?? null
})

const activeContent = computed<string>(() => {
  const rec = activeRecord.value
  if (!rec) return ''
  return rec.markdown ?? rec.text ?? ''
})

const isActiveMarkdown = computed(() => activeDocKey.value.endsWith('.md'))

const activeStats = computed(() => {
  const content = activeContent.value
  const lines = content ? content.split(/\r?\n/).length : 0
  return {
    chars: content.length,
    lines,
  }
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

async function startSummary() {
  if (!client || !outputsData.value || summarizing.value) return
  const { course_id, lesson_id } = outputsData.value
  summarizing.value = true
  errorNotice.value = successNotice.value = ''
  try {
    const result = await client.rpc<ExtractResponse>('processing.summarize_lesson', { course_id, lesson_id })
    successNotice.value = `AI 总结任务已提交（任务 ID：${result.task.id}）`
  } catch (error) {
    errorNotice.value = extractErrorMessage(error, '生成 AI 总结失败')
  } finally {
    summarizing.value = false
  }
}

async function goToLesson(target: 'ai_summary' | 'classroom', tab?: 'downloads') {
  if (!client || !outputsData.value) return
  const {course_id, lesson_id} = outputsData.value
  try {
    await client.apiFetch('_navigate', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({ target, course_id, lesson_id, tab }),
    })
  } catch (error) {
    errorNotice.value = error instanceof Error ? error.message : '目标插件不可用'
  }
}

async function fetchOutputs(): Promise<void> {
  if (!client) return
  const ids = validateInputs()
  if (!ids) return

  loadingOutputs.value = true
  errorNotice.value = ''
  successNotice.value = ''

  try {
    const path = `courses/${encodeURIComponent(ids.cid)}/lessons/${encodeURIComponent(ids.lid)}/outputs`
    const data = await client.apiFetch<LessonOutputsResponse>(path)
    outputsData.value = data
    const keys = Object.keys(data.outputs)
    if (keys.length > 0) {
      if (!activeDocKey.value || !(activeDocKey.value in data.outputs)) {
        const preferred = DOC_ORDER.find((name) => name in data.outputs)
        activeDocKey.value = preferred ?? keys[0]
      }
      viewMode.value = activeDocKey.value.endsWith('.md') ? 'rendered' : 'raw'
    } else {
      activeDocKey.value = ''
    }
    const label = data.lesson_title
      ? `${data.course_title ? `${data.course_title} · ` : ''}${data.lesson_title}`
      : `${ids.cid} / ${ids.lid}`
    recordRecentLesson(ids.cid, ids.lid, label)
  } catch (error) {
    outputsData.value = null
    activeDocKey.value = ''
    errorNotice.value = extractErrorMessage(error, '读取课次输出失败')
  } finally {
    loadingOutputs.value = false
  }
}

async function startExtraction(): Promise<void> {
  if (!client) return
  const ids = validateInputs()
  if (!ids) return

  extracting.value = true
  errorNotice.value = ''
  successNotice.value = ''

  try {
    const path = `courses/${encodeURIComponent(ids.cid)}/lessons/${encodeURIComponent(ids.lid)}/extract`
    const response = await client.apiFetch<ExtractResponse>(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ run_ocr: runOcr.value }),
    })
    submittedTask.value = response.task
    successNotice.value = `文字提取任务已提交（任务 ID：${response.task.id}），可在宿主任务中心查看实时进度，完成后点击“刷新输出”。`
    recordRecentLesson(ids.cid, ids.lid, `${ids.cid} / ${ids.lid}`)
  } catch (error) {
    errorNotice.value = extractErrorMessage(error, '启动文字提取任务失败')
  } finally {
    extracting.value = false
  }
}

async function copyActiveDocument(): Promise<void> {
  if (!activeContent.value) return
  const ok = await copyTextToClipboard(activeContent.value)
  if (ok) {
    copiedFilename.value = activeDocKey.value
    window.clearTimeout(copyResetTimer)
    copyResetTimer = window.setTimeout(() => {
      copiedFilename.value = ''
    }, 2000)
  } else {
    errorNotice.value = '复制失败，请手动选中文本复制。'
  }
}

async function downloadActiveDocument(): Promise<void> {
  if (!client || !activeRecord.value) return
  downloading.value = true
  errorNotice.value = ''

  try {
    const signed = await client.signMedia({
      root: 'outputs',
      path: activeRecord.value.relative_path,
      purpose: 'download',
    })
    const anchor = document.createElement('a')
    anchor.href = signed.fullUrl
    anchor.download = activeDocKey.value || 'output.md'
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
    void fetchOutputs()
  }
}

function onTabChange(nextKey: string): void {
  activeDocKey.value = nextKey
  viewMode.value = nextKey.endsWith('.md') ? 'rendered' : 'raw'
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
      return '执行中'
    case 'succeeded':
    case 'completed':
      return '已完成'
    case 'failed':
    case 'error':
      return '执行失败'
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

  const handle = await connectPluginBridge('processing', (config) => {
    currentTheme.value = config.theme
  })
  client = handle.client
  bridgeMode.value = handle.mode
  bridgeError.value = handle.errorMessage
  currentTheme.value = handle.theme
  unsubscribeTheme = handle.unsubscribeTheme

  if (
    handle.mode === 'connected' &&
    isValidLessonIdentifier(courseId.value) &&
    isValidLessonIdentifier(lessonId.value)
  ) {
    await fetchOutputs()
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
        <span class="plugin-header__eyebrow">Processing Pipeline</span>
        <h1 class="plugin-header__title">文字提取与输出阅读器</h1>
        <p class="plugin-header__subtitle">
          触发课次本地语音转写与课件 PPT OCR，统一阅读、复制并安全下载各阶段产物。
        </p>
      </div>
      <div class="plugin-header__actions">
        <FcBadge
          v-if="bridgeMode === 'connected'"
          tone="success"
          dot
        >
          已连接桌面宿主
        </FcBadge>
        <FcBadge
          v-else-if="bridgeMode === 'connecting'"
          tone="primary"
          dot
          pulse
        >
          正在建立宿主桥接
        </FcBadge>
        <FcBadge
          v-else-if="bridgeMode === 'standalone'"
          tone="warning"
          dot
        >
          独立预览模式
        </FcBadge>
        <FcBadge v-else tone="danger" dot>桥接失败</FcBadge>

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
      title="当前处于独立预览模式（未检测到宿主 #child 凭证）"
    >
      请在 FuckClassroom 桌面端主窗口中打开「文字提取与输出」插件页面，以自动获取受限作用域令牌并访问课次数据。
    </FcBanner>

    <FcBanner
      v-else-if="bridgeMode === 'error'"
      tone="danger"
      title="插件桥接初始化失败"
    >
      {{ bridgeError }}
    </FcBanner>

    <FcBanner
      v-if="errorNotice"
      tone="danger"
      title="操作未完成"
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

    <FcCard
      title="选择课次并触发文字提取"
      subtitle="支持通过 URL 参数 (?course_id=...&lesson_id=...) 自动带入上下文，或手动输入课次标识。"
    >
      <form class="lesson-form" @submit.prevent="fetchOutputs">
        <label class="field">
          <span class="field__label">课程 ID (course_id)</span>
          <input
            v-model="courseId"
            class="field__input"
            type="text"
            placeholder="例如：course_2026_01"
            autocomplete="off"
          />
        </label>

        <label class="field">
          <span class="field__label">课次 ID (lesson_id)</span>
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
          :loading="loadingOutputs"
          :disabled="!canSubmitLesson"
        >
          读取已有输出
        </FcButton>
      </form>

      <div class="form-controls">
        <FcSwitch
          v-model="runOcr"
          label="同时执行课件 PPT OCR"
          description="启用后将自动识别课件幻灯片中的截图与公式文字（需启用 OCR 插件）。"
          :disabled="!isConnected"
        />

        <div class="form-buttons">
          <FcButton
            variant="primary"
            :loading="extracting"
            :disabled="!canSubmitLesson"
            @click="startExtraction"
          >
            开始文字提取
          </FcButton>
        </div>
      </div>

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
      title="最近提交的提取任务"
      subtitle="任务在后端异步执行，完成后点击右侧按钮刷新课次文档。"
    >
      <template #actions>
        <FcButton
          size="sm"
          variant="secondary"
          :loading="loadingOutputs"
          :disabled="!canSubmitLesson"
          @click="fetchOutputs"
        >
          刷新输出文件
        </FcButton>
      </template>

      <div class="task-panel">
        <div class="task-panel__top">
          <div class="task-panel__meta">
            <FcBadge :tone="taskTone(submittedTask.status)" dot :pulse="submittedTask.status === 'running'">
              {{ taskStatusLabel(submittedTask.status) }}
            </FcBadge>
            <strong>{{ submittedTask.title || '提取文字' }}</strong>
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
      :title="outputsData ? `${outputsData.course_title} · ${outputsData.lesson_title}` : '课次文档输出'"
      :subtitle="
        outputsData
          ? `课程 ${outputsData.course_id} / 课次 ${outputsData.lesson_id} · 共 ${orderedDocKeys.length} 份可用文档`
          : '输入课程与课次 ID 后即可加载语音转写、课件 OCR、合并全文与 AI 总结。'
      "
    >
      <template v-if="outputsData" #actions>
        <FcButton size="sm" variant="ghost" @click="goToLesson('classroom')">返回课程</FcButton>
        <FcButton size="sm" variant="ghost" @click="goToLesson('classroom', 'downloads')">本地文件</FcButton>
        <FcButton v-if="orderedDocKeys.includes('combined.md')" size="sm" :disabled="summarizing" @click="startSummary">生成 AI 总结</FcButton>
        <FcButton size="sm" variant="ghost" @click="goToLesson('ai_summary')">查看总结</FcButton>
        <FcButton
          size="sm"
          variant="ghost"
          :loading="loadingOutputs"
          @click="fetchOutputs"
        >
          刷新
        </FcButton>
      </template>

      <div v-if="outputsData && orderedDocKeys.length > 0" class="reader-shell">
        <FcTabs
          :items="docTabs"
          :model-value="activeDocKey"
          variant="underline"
          aria-label="课次输出文档切换"
          @update:model-value="onTabChange"
        />

        <div v-if="activeRecord" class="reader-toolbar">
          <div class="reader-meta">
            <FcBadge tone="primary" size="sm">{{ activeDocKey }}</FcBadge>
            <FcBadge tone="neutral" size="sm">{{ formatBytes(activeRecord.size_bytes) }}</FcBadge>
            <FcBadge tone="neutral" size="sm">更新于 {{ formatDateTime(activeRecord.modified_at) }}</FcBadge>
            <FcBadge tone="neutral" size="sm">{{ activeStats.chars }} 字符 · {{ activeStats.lines }} 行</FcBadge>
          </div>

          <div class="reader-actions">
            <FcButton
              v-if="isActiveMarkdown"
              size="sm"
              variant="ghost"
              @click="viewMode = viewMode === 'rendered' ? 'raw' : 'rendered'"
            >
              {{ viewMode === 'rendered' ? '查看源码' : '阅读视图' }}
            </FcButton>

            <FcButton
              size="sm"
              variant="secondary"
              :disabled="!activeContent"
              @click="copyActiveDocument"
            >
              {{ copiedFilename === activeDocKey ? '已复制到剪贴板' : '复制全文' }}
            </FcButton>

            <FcButton
              size="sm"
              variant="primary"
              :loading="downloading"
              :disabled="!isConnected"
              @click="downloadActiveDocument"
            >
              下载文件
            </FcButton>
          </div>
        </div>

        <div class="reader-content">
          <SafeMarkdown
            v-if="isActiveMarkdown && viewMode === 'rendered'"
            :source="activeContent"
          />
          <pre v-else class="raw-viewer">{{ activeContent }}</pre>
        </div>
      </div>

      <FcEmptyState
        v-else-if="outputsData && orderedDocKeys.length === 0"
        title="该课次尚未生成任何文字产物"
        description="点击上方「开始文字提取」即可自动生成语音转写与课件 OCR 文档。"
      >
        <template #action>
          <FcButton
            variant="primary"
            :loading="extracting"
            :disabled="!canSubmitLesson"
            @click="startExtraction"
          >
            立即开始文字提取
          </FcButton>
        </template>
      </FcEmptyState>

      <FcEmptyState
        v-else
        title="等待选择课次"
        description="请输入课程 ID 和课次 ID 并点击「读取已有输出」，或从课堂页面携带上下文跳转。"
      />
    </FcCard>
  </main>
</template>
