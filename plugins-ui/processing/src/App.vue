<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  FcBadge,
  FcBanner,
  FcButton,
  FcEmptyState,
  FcExpander,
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
  ActiveBatchResponse,
  BatchExtractResponse,
  BatchLessonStatus,
  BatchSnapshot,
  CourseSummary,
  ExtractResponse,
  LessonOutputsResponse,
  LessonSummary,
  OutputRecord,
  ProcessingCoursesResponse,
  ProcessingLessonsResponse,
  RecentLessonEntry,
  SelectedLessonEntry,
  TaskSnapshot,
  TaskStatusResponse,
  TermSummary,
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
  'ppt_ocr.md': '课件识别',
  'ocr.md': '课件识别',
  'combined.md': '合并全文',
  'summary.md': 'AI 总结',
  'local_transcript.txt': '原始文本',
}

const bridgeMode = ref<BridgeMode>('connecting')
const bridgeError = ref('')
const currentTheme = ref<Theme>('light')
let client: PluginUiClient | null = null
let unsubscribeTheme: (() => void) | undefined

const workspaceTab = ref<'batch' | 'reader'>('batch')

// Batch processing state
const loggedIn = ref(true)
const hadCachedCourses = ref(false)
const terms = ref<TermSummary[]>([])
const selectedTermId = ref('')
const courses = ref<CourseSummary[]>([])
const selectedCourseId = ref('')
const lessons = ref<LessonSummary[]>([])
const loadingCourses = ref(false)
const loadingLessons = ref(false)
const lessonQuery = ref('')
const onlyUnprocessed = ref(false)
const selectedMap = ref<Record<string, SelectedLessonEntry>>({})
const batchExtracting = ref(false)

// Single-lesson & reader state
const courseId = ref('')
const lessonId = ref('')
const runOcr = ref(true)
const startPaused = ref(false)
const recentLessons = ref<RecentLessonEntry[]>([])

const loadingOutputs = ref(false)
const extracting = ref(false)
const summarizing = ref(false)
const downloading = ref(false)
const copiedFilename = ref('')
let copyResetTimer: number | undefined
let taskPollTimer: number | undefined

const outputsData = ref<LessonOutputsResponse | null>(null)
const activeDocKey = ref('')
const viewMode = ref<'rendered' | 'raw'>('rendered')
const submittedTask = ref<TaskSnapshot | null>(null)
const batchSnapshot = ref<BatchSnapshot | null>(null)
const errorNotice = ref('')
const successNotice = ref('')

const batchItemMap = computed<Record<string, BatchLessonStatus>>(() => {
  const map: Record<string, BatchLessonStatus> = {}
  const items = batchSnapshot.value?.items
  if (!items) return map
  for (const item of items) {
    map[selectionKey(item.course_id, item.lesson_id)] = item
  }
  return map
})

function lessonBatchState(lesson: LessonSummary): BatchLessonStatus | null {
  if (!selectedCourseId.value) return null
  return batchItemMap.value[selectionKey(selectedCourseId.value, lesson.id)] ?? null
}

function isLessonBusy(lesson: LessonSummary): boolean {
  const status = lessonBatchState(lesson)?.status
  return status === 'running' || status === 'queued'
}

const activeRunningItems = computed<BatchLessonStatus[]>(() => {
  const snap = batchSnapshot.value
  if (!snap) return []
  const running = snap.items.filter((item) => item.status === 'running')
  if (running.length > 0) return running
  return snap.current ? [snap.current] : []
})

const parallelSummaryText = computed<string>(() => {
  const snap = batchSnapshot.value
  if (!snap) return ''
  const asrCount = snap.active_asr?.length ?? 0
  const ocrCount = snap.active_ocr?.length ?? 0
  const prefetched = snap.prefetched_count ?? 0
  const prefetchLimit = snap.prefetch_limit ?? 0
  const parts: string[] = []
  if (asrCount > 0 || ocrCount > 0) {
    parts.push(`转写中 ${asrCount}`)
    parts.push(`OCR 中 ${ocrCount}`)
  }
  if (prefetchLimit > 0) {
    parts.push(`已预下载 ${prefetched}/${prefetchLimit}`)
  }
  return parts.join(' · ')
})

function formatStageStatus(item: BatchLessonStatus): string {
  const parts: string[] = []
  const asr = item.asr_status
  if (asr === 'running') {
    parts.push(`转写 ${item.asr_progress ?? 0}%`)
  } else if (asr === 'prefetching') {
    parts.push('音频预下载中')
  } else if (asr === 'audio_ready') {
    parts.push('音频已预下载')
  } else if (asr === 'succeeded') {
    parts.push('转写已完成')
  } else if (asr === 'failed') {
    parts.push('转写失败')
  }

  const ocr = item.ocr_status
  if (ocr === 'running') {
    parts.push(`OCR ${item.ocr_progress ?? 0}%`)
  } else if (ocr === 'succeeded') {
    parts.push('OCR 已完成')
  } else if (ocr === 'failed') {
    parts.push('OCR 失败')
  } else if (ocr === 'queued' && (asr === 'running' || asr === 'succeeded')) {
    parts.push('OCR 排队中')
  }

  if (parts.length > 0) return parts.join(' · ')
  return item.message && item.message !== '等待处理' ? item.message : ''
}

const isConnected = computed(() => bridgeMode.value === 'connected' && client !== null)

const selectedCourse = computed<CourseSummary | null>(
  () => courses.value.find((item) => item.id === selectedCourseId.value) ?? null,
)

function isLessonDone(lesson: LessonSummary): boolean {
  return lesson.has_transcript
}

function isLessonSelectable(lesson: LessonSummary): boolean {
  return loggedIn.value && lesson.has_video && !isLessonDone(lesson) && !isLessonBusy(lesson)
}

const visibleLessons = computed<LessonSummary[]>(() => {
  const q = lessonQuery.value.trim().toLowerCase()
  return lessons.value.filter((lesson) => {
    if (onlyUnprocessed.value && isLessonDone(lesson)) return false
    if (!q) return true
    return (
      lesson.title.toLowerCase().includes(q) ||
      lesson.lecturer.toLowerCase().includes(q) ||
      lesson.start_at.toLowerCase().includes(q)
    )
  })
})

const selectableVisibleLessons = computed<LessonSummary[]>(() =>
  visibleLessons.value.filter((lesson) => isLessonSelectable(lesson)),
)

function selectionKey(cid: string, lid: string): string {
  return `${cid}::${lid}`
}

function isLessonSelected(lid: string): boolean {
  if (!selectedCourseId.value) return false
  return selectionKey(selectedCourseId.value, lid) in selectedMap.value
}

const totalSelectedCount = computed(() => Object.keys(selectedMap.value).length)

const visibleSelectedCount = computed(() => {
  if (!selectedCourseId.value) return 0
  return selectableVisibleLessons.value.reduce(
    (count, lesson) => count + (isLessonSelected(lesson.id) ? 1 : 0),
    0,
  )
})

const currentCourseSelectedCount = computed(() => {
  if (!selectedCourseId.value) return 0
  return lessons.value.reduce(
    (count, lesson) => count + (isLessonSelectable(lesson) && isLessonSelected(lesson.id) ? 1 : 0),
    0,
  )
})

const otherCoursesSelectedCount = computed(() =>
  Math.max(0, totalSelectedCount.value - currentCourseSelectedCount.value),
)

const allVisibleSelected = computed(
  () =>
    selectableVisibleLessons.value.length > 0 &&
    visibleSelectedCount.value === selectableVisibleLessons.value.length,
)

const someVisibleSelected = computed(
  () => visibleSelectedCount.value > 0 && !allVisibleSelected.value,
)

const workspaceTabs = computed<FcTabItem[]>(() => [
  {
    id: 'batch',
    label: '批量处理',
    badge: totalSelectedCount.value > 0 ? totalSelectedCount.value : undefined,
  },
  {
    id: 'reader',
    label: '单课阅读',
  },
])

const canSubmitLesson = computed(
  () =>
    isConnected.value &&
    isValidLessonIdentifier(courseId.value) &&
    isValidLessonIdentifier(lessonId.value),
)

const canExtractLesson = computed(() => {
  const data = outputsData.value
  return loggedIn.value && canSubmitLesson.value && !loadingOutputs.value && data?.has_video &&
    data.course_id === courseId.value.trim() && data.lesson_id === lessonId.value.trim()
})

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
  return { chars: content.length, lines }
})

function formatDuration(seconds: number | null | undefined): string {
  if (!seconds || seconds <= 0) return ''
  const mins = Math.round(seconds / 60)
  if (mins < 60) return `${mins} 分钟`
  const h = Math.floor(mins / 60)
  const m = mins % 60
  return m > 0 ? `${h} 小时 ${m} 分钟` : `${h} 小时`
}

function lessonMetaText(lesson: LessonSummary): string {
  const parts: string[] = []
  if (lesson.start_at) parts.push(lesson.start_at)
  const dur = formatDuration(lesson.duration_seconds)
  if (dur) parts.push(dur)
  if (lesson.lecturer) parts.push(lesson.lecturer)
  return parts.join(' · ')
}

function toggleLesson(lesson: LessonSummary): void {
  if (!isLessonSelectable(lesson)) return
  const cid = selectedCourseId.value
  if (!cid) return
  const key = selectionKey(cid, lesson.id)
  const next = { ...selectedMap.value }
  if (key in next) {
    delete next[key]
  } else {
    next[key] = {
      courseId: cid,
      lessonId: lesson.id,
      courseTitle: selectedCourse.value?.title ?? cid,
      lessonTitle: lesson.title,
    }
  }
  selectedMap.value = next
}

function selectAllVisible(): void {
  const cid = selectedCourseId.value
  if (!cid || selectableVisibleLessons.value.length === 0) return
  const next = { ...selectedMap.value }
  const courseTitle = selectedCourse.value?.title ?? cid
  for (const lesson of selectableVisibleLessons.value) {
    next[selectionKey(cid, lesson.id)] = {
      courseId: cid,
      lessonId: lesson.id,
      courseTitle,
      lessonTitle: lesson.title,
    }
  }
  selectedMap.value = next
}

function deselectAll(): void {
  selectedMap.value = {}
}

function toggleMasterCheckbox(): void {
  const cid = selectedCourseId.value
  if (!cid || selectableVisibleLessons.value.length === 0) return
  if (allVisibleSelected.value) {
    const next = { ...selectedMap.value }
    for (const lesson of selectableVisibleLessons.value) {
      delete next[selectionKey(cid, lesson.id)]
    }
    selectedMap.value = next
  } else {
    selectAllVisible()
  }
}

function stopTaskPolling(): void {
  if (taskPollTimer !== undefined) {
    window.clearInterval(taskPollTimer)
    taskPollTimer = undefined
  }
}

const changingPause = ref(false)

async function togglePause(): Promise<void> {
  const task = submittedTask.value
  if (!client || !task || changingPause.value) return
  changingPause.value = true
  try {
    const response = await client.apiFetch<TaskStatusResponse>(
      `tasks/${encodeURIComponent(task.id)}/pause?paused=${!task.paused}`, { method: 'POST' },
    )
    if (submittedTask.value?.id === task.id) submittedTask.value = response.task
  } catch (error) {
    errorNotice.value = extractErrorMessage(error, '无法更改暂停状态')
  } finally {
    changingPause.value = false
  }
}

function startTaskPolling(taskId: string): void {
  stopTaskPolling()
  if (!client || !taskId) return
  taskPollTimer = window.setInterval(async () => {
    if (!client) {
      stopTaskPolling()
      return
    }
    try {
      const prevCompleted = batchSnapshot.value?.completed ?? 0
      const resp = await client.apiFetch<TaskStatusResponse>(
        `tasks/${encodeURIComponent(taskId)}`,
      )
      submittedTask.value = resp.task
      if (resp.batch !== undefined) {
        batchSnapshot.value = resp.batch
      }
      const nextCompleted = resp.batch?.completed ?? prevCompleted
      const finished = resp.task.status !== 'running' && resp.task.status !== 'queued'
      if (nextCompleted > prevCompleted && selectedCourseId.value && !finished) {
        void loadLessons(selectedCourseId.value)
      }
      if (finished) {
        stopTaskPolling()
        if (selectedCourseId.value) {
          void loadLessons(selectedCourseId.value)
        }
        if (workspaceTab.value === 'reader' && canSubmitLesson.value) {
          void fetchOutputs()
        }
      }
    } catch {
      stopTaskPolling()
    }
  }, 1200)
}

async function restoreActiveBatch(): Promise<void> {
  if (!client) return
  try {
    const resp = await client.apiFetch<ActiveBatchResponse>('batch/active')
    if (resp.task && resp.batch) {
      submittedTask.value = resp.task
      batchSnapshot.value = resp.batch
      if (resp.task.status === 'running' || resp.task.status === 'queued') {
        startTaskPolling(resp.task.id)
      }
    }
  } catch {
    // Non-blocking
  }
}

async function loadCourses(refresh = false): Promise<void> {
  if (!client) return
  loadingCourses.value = true
  errorNotice.value = ''
  try {
    const params = new URLSearchParams()
    if (selectedTermId.value) params.set('term_id', selectedTermId.value)
    if (refresh) params.set('refresh', 'true')
    const query = params.toString()
    const data = await client.apiFetch<ProcessingCoursesResponse>(
      query ? `courses?${query}` : 'courses',
    )
    loggedIn.value = data.logged_in
    terms.value = data.terms
    if (!selectedTermId.value && data.selected_term_id) {
      selectedTermId.value = data.selected_term_id
    }
    courses.value = data.courses
    if (data.logged_in) {
      hadCachedCourses.value = false
    } else {
      selectedMap.value = {}
      if (data.courses.length > 0) {
        hadCachedCourses.value = true
      } else {
        selectedCourseId.value = ''
        lessons.value = []
        return
      }
    }
    const stillExists = courses.value.some((item) => item.id === selectedCourseId.value)
    if (!stillExists) {
      selectedCourseId.value = courses.value[0]?.id ?? ''
    }
    if (selectedCourseId.value) {
      await loadLessons(selectedCourseId.value, data.logged_in ? refresh : false)
    } else {
      lessons.value = []
    }
  } catch (error) {
    errorNotice.value = extractErrorMessage(error, '加载课程列表失败')
  } finally {
    loadingCourses.value = false
  }
}

let checkingLogin = false

async function checkLoginStatusSilently(): Promise<void> {
  if (!client || !isConnected.value || loggedIn.value || loadingCourses.value || checkingLogin) return
  checkingLogin = true
  try {
    const params = new URLSearchParams()
    if (selectedTermId.value) params.set('term_id', selectedTermId.value)
    const query = params.toString()
    const data = await client.apiFetch<ProcessingCoursesResponse>(
      query ? `courses?${query}` : 'courses',
    )
    if (!data.logged_in) return
    loggedIn.value = true
    hadCachedCourses.value = false
    terms.value = data.terms
    if (!selectedTermId.value && data.selected_term_id) {
      selectedTermId.value = data.selected_term_id
    }
    courses.value = data.courses
    const stillExists = courses.value.some((item) => item.id === selectedCourseId.value)
    if (!stillExists) {
      selectedCourseId.value = courses.value[0]?.id ?? ''
    }
    if (selectedCourseId.value) {
      await loadLessons(selectedCourseId.value, false)
    } else {
      lessons.value = []
    }
  } catch {
    // Non-blocking silent refresh
  } finally {
    checkingLogin = false
  }
}

function onWindowFocus(): void {
  void checkLoginStatusSilently()
}

function onVisibilityChange(): void {
  if (document.visibilityState === 'visible') {
    void checkLoginStatusSilently()
  }
}

async function loadLessons(cid: string, refresh = false): Promise<void> {
  if (!client || !cid) return
  loadingLessons.value = true
  errorNotice.value = ''
  try {
    const path = refresh
      ? `courses/${encodeURIComponent(cid)}/lessons?refresh=true`
      : `courses/${encodeURIComponent(cid)}/lessons`
    const data = await client.apiFetch<ProcessingLessonsResponse>(path)
    if (selectedCourseId.value === cid) {
      lessons.value = data.lessons
      const next = { ...selectedMap.value }
      let changed = false
      for (const lesson of data.lessons) {
        const key = selectionKey(cid, lesson.id)
        if (!isLessonSelectable(lesson) && key in next) {
          delete next[key]
          changed = true
        }
      }
      if (changed) selectedMap.value = next
    }
  } catch (error) {
    errorNotice.value = extractErrorMessage(error, '加载课次列表失败')
    if (selectedCourseId.value === cid) {
      lessons.value = []
    }
  } finally {
    loadingLessons.value = false
  }
}

function onTermChange(event: Event): void {
  selectedTermId.value = (event.target as HTMLSelectElement).value
  selectedCourseId.value = ''
  void loadCourses(false)
}

function onCourseChange(event: Event): void {
  const nextId = (event.target as HTMLSelectElement).value
  selectedCourseId.value = nextId
  lessonQuery.value = ''
  if (nextId) {
    void loadLessons(nextId, false)
  } else {
    lessons.value = []
  }
}

async function startBatchExtraction(): Promise<void> {
  if (!client || batchExtracting.value) return
  const entries = Object.values(selectedMap.value)
  if (entries.length === 0) return

  batchExtracting.value = true
  errorNotice.value = ''
  successNotice.value = ''

  try {
    const response = await client.apiFetch<BatchExtractResponse>('batch/extract', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        items: entries.map((item) => ({
          course_id: item.courseId,
          lesson_id: item.lessonId,
        })),
        run_ocr: runOcr.value,
        ...(startPaused.value ? { start_paused: true } : {}),
      }),
    })
    submittedTask.value = response.task
    batchSnapshot.value = response.batch ?? null
    successNotice.value = startPaused.value ? `已暂停排队（${response.count} 课次）` : `已开始批量提取（${response.count} 课次）`
    startPaused.value = false
    selectedMap.value = {}
    startTaskPolling(response.task.id)
  } catch (error) {
    errorNotice.value = extractErrorMessage(error, '启动批量提取失败')
  } finally {
    batchExtracting.value = false
  }
}

function openLessonOutputs(lesson: LessonSummary): void {
  if (!selectedCourseId.value) return
  courseId.value = selectedCourseId.value
  lessonId.value = lesson.id
  workspaceTab.value = 'reader'
  if (isConnected.value) {
    void fetchOutputs()
  }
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
    errorNotice.value = '请输入有效的课程编号与课次编号。'
    return null
  }
  return { cid, lid }
}

async function startSummary(): Promise<void> {
  if (!client || !outputsData.value || summarizing.value) return
  const { course_id, lesson_id } = outputsData.value
  summarizing.value = true
  errorNotice.value = successNotice.value = ''
  try {
    await client.rpc<ExtractResponse>('processing.summarize_lesson', { course_id, lesson_id })
    successNotice.value = '正在生成 AI 总结'
  } catch (error) {
    errorNotice.value = extractErrorMessage(error, '生成 AI 总结失败')
  } finally {
    summarizing.value = false
  }
}

async function goToLesson(
  target: 'ai_summary' | 'classroom',
  tab?: 'courses' | 'downloads',
  targetLesson?: { courseId: string; lessonId: string },
): Promise<void> {
  if (!client) return
  const cid = targetLesson?.courseId || outputsData.value?.course_id || selectedCourseId.value || courseId.value
  const lid = targetLesson?.lessonId || outputsData.value?.lesson_id || lessonId.value
  try {
    await client.apiFetch('_navigate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(tab === 'courses' ? { target } : { target, course_id: cid, lesson_id: lid, tab }),
    })
  } catch (error) {
    errorNotice.value = error instanceof Error ? error.message : '目标页面不可用'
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
  if (!client || !canExtractLesson.value) return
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
    batchSnapshot.value = null
    successNotice.value = '已开始提取文字'
    recordRecentLesson(ids.cid, ids.lid, `${ids.cid} / ${ids.lid}`)
    startTaskPolling(response.task.id)
  } catch (error) {
    errorNotice.value = extractErrorMessage(error, '启动文字提取失败')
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
    errorNotice.value = '复制失败，请手动选中复制。'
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

function onWorkspaceTabChange(nextTab: string): void {
  workspaceTab.value = nextTab === 'reader' ? 'reader' : 'batch'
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
      return '进行中'
    case 'succeeded':
    case 'completed':
      return '已完成'
    case 'failed':
    case 'error':
      return '失败'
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
  if (isValidLessonIdentifier(courseId.value) && isValidLessonIdentifier(lessonId.value)) {
    workspaceTab.value = 'reader'
  }

  const handle = await connectPluginBridge('processing', (config) => {
    currentTheme.value = config.theme
  })
  client = handle.client
  bridgeMode.value = handle.mode
  bridgeError.value = handle.errorMessage
  currentTheme.value = handle.theme
  unsubscribeTheme = handle.unsubscribeTheme

  window.addEventListener('focus', onWindowFocus)
  document.addEventListener('visibilitychange', onVisibilityChange)

  if (handle.mode === 'connected') {
    if (isValidLessonIdentifier(courseId.value) && isValidLessonIdentifier(lessonId.value)) {
      selectedCourseId.value = courseId.value
      await Promise.all([fetchOutputs(), loadCourses(false), restoreActiveBatch()])
    } else {
      await Promise.all([loadCourses(false), restoreActiveBatch()])
    }
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('focus', onWindowFocus)
  document.removeEventListener('visibilitychange', onVisibilityChange)
  window.clearTimeout(copyResetTimer)
  stopTaskPolling()
  unsubscribeTheme?.()
  client?.destroy()
})
</script>

<template>
  <main class="plugin-page" data-fc-tag="line">
    <header class="plugin-header">
      <div class="plugin-header__titles">
        <h1 class="plugin-header__title">文字提取</h1>
      </div>
      <div class="plugin-header__actions">
        <FcButton
          v-if="bridgeMode === 'standalone'"
          size="sm"
          variant="ghost"
          @click="togglePreviewTheme"
        >
          切换{{ currentTheme === 'dark' ? '浅色' : '深色' }}
        </FcButton>
      </div>
    </header>

    <FcBanner
      v-if="bridgeMode === 'standalone'"
      tone="info"
      title="预览模式"
    >请在桌面应用中打开此功能。</FcBanner>

    <FcBanner
      v-else-if="bridgeMode === 'error'"
      tone="danger"
      title="连接失败"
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
      title="已提交"
      dismissible
      @dismiss="successNotice = ''"
    >
      {{ successNotice }}
    </FcBanner>

    <FcTabs
      :items="workspaceTabs"
      :model-value="workspaceTab"
      variant="underline"
      aria-label="课次处理视图切换"
      @update:model-value="onWorkspaceTabChange"
    />

    <!-- Active Task Strip -->
    <section v-if="submittedTask" class="task-strip" aria-label="提取进度">
      <div class="task-strip__top">
        <div class="task-strip__meta">
          <FcBadge
            :tone="taskTone(submittedTask.status)"
            dot
            :pulse="submittedTask.status === 'running'"
          >
            {{ submittedTask.paused && submittedTask.status === 'running' ? '暂停中' : taskStatusLabel(submittedTask.status) }}
          </FcBadge>
          <strong>{{ submittedTask.title || '提取文字' }}</strong>
          <span v-if="batchSnapshot" class="task-strip__detail">
            已完成 {{ batchSnapshot.completed }} / {{ batchSnapshot.total }}
            <template v-if="batchSnapshot.failed > 0">
              · 失败 {{ batchSnapshot.failed }}
            </template>
            <template v-if="submittedTask.status === 'running' && parallelSummaryText">
              · {{ parallelSummaryText }}
            </template>
          </span>
          <span v-else-if="submittedTask.message" class="task-strip__detail">
            {{ submittedTask.message }}
          </span>
        </div>

        <FcButton
          v-if="submittedTask.paused !== undefined && submittedTask.status === 'running'"
          size="sm"
          :loading="changingPause"
          @click="togglePause"
        >
          {{ submittedTask.paused ? '继续' : '暂停' }}
        </FcButton>
        <FcButton
          v-if="workspaceTab === 'batch' && selectedCourseId"
          size="sm"
          variant="ghost"
          :loading="loadingLessons"
          @click="loadLessons(selectedCourseId, false)"
        >
          刷新列表
        </FcButton>
        <FcButton
          v-else-if="workspaceTab === 'reader' && canSubmitLesson"
          size="sm"
          variant="ghost"
          :loading="loadingOutputs"
          @click="fetchOutputs"
        >
          刷新输出
        </FcButton>
      </div>

      <FcProgressBar
        :value="submittedTask.progress"
        :indeterminate="submittedTask.status === 'queued' && submittedTask.progress === 0"
        :tone="
          submittedTask.status === 'failed'
            ? 'danger'
            : submittedTask.status === 'succeeded'
              ? 'success'
              : 'primary'
        "
        :label="activeRunningItems.length > 0 ? '' : (submittedTask.detail_message || '')"
        show-percent
      />

      <div v-if="activeRunningItems.length > 0" class="task-strip__active-list">
        <div
          v-for="item in activeRunningItems"
          :key="`${item.course_id}::${item.lesson_id}`"
          class="task-strip__active-item"
        >
          <div class="task-strip__current-head">
            <span class="task-strip__current-label">{{ item.label }}</span>
            <span class="task-strip__current-msg">
              {{ submittedTask.paused ? '已请求暂停' : formatStageStatus(item) || item.message }}
            </span>
          </div>
          <div class="task-strip__mini-bar" aria-hidden="true">
            <i :style="{ width: `${item.progress}%` }" />
          </div>
        </div>
      </div>
    </section>

    <!-- Batch Processing Workspace -->
    <section v-if="workspaceTab === 'batch'" class="batch-shell">
      <div v-if="!loggedIn && isConnected && courses.length === 0 && !hadCachedCourses" class="batch-surface">
        <FcEmptyState
          title="请先登录课程录播"
          description="登录后即可按课程批量选择并提取课次文字。"
        >
          <template #action>
            <FcButton variant="primary" @click="goToLesson('classroom', 'courses')">
              前往课程录播
            </FcButton>
          </template>
        </FcEmptyState>
      </div>

      <template v-else>
        <div class="batch-filters">
          <select
            class="fluent-select batch-filters__term"
            aria-label="选择学期"
            :value="selectedTermId"
            :disabled="!isConnected || loadingCourses"
            @change="onTermChange"
          >
            <option
              v-for="term in terms"
              :key="term.id"
              :value="term.id"
            >
              {{ term.name }}
            </option>
            <option value="__all__">全部学期</option>
          </select>

          <select
            class="fluent-select batch-filters__course"
            aria-label="选择课程"
            :value="selectedCourseId"
            :disabled="!isConnected || loadingCourses || courses.length === 0"
            @change="onCourseChange"
          >
            <option v-if="courses.length === 0" value="">暂无课程</option>
            <option
              v-for="course in courses"
              :key="course.id"
              :value="course.id"
            >
              {{ course.title }}{{ course.teacher ? ` · ${course.teacher}` : '' }}
            </option>
          </select>

          <input
            v-model="lessonQuery"
            class="fluent-input batch-filters__search"
            type="search"
            placeholder="筛选课次"
            aria-label="筛选课次"
            :disabled="!isConnected || lessons.length === 0"
          />

          <button
            type="button"
            class="filter-toggle"
            :class="{ 'filter-toggle--active': onlyUnprocessed }"
            :disabled="!isConnected || lessons.length === 0"
            @click="onlyUnprocessed = !onlyUnprocessed"
          >
            仅看未提取
          </button>

          <FcButton
            size="sm"
            variant="ghost"
            :loading="loadingCourses || loadingLessons"
            :disabled="!isConnected || !loggedIn"
            @click="loadCourses(true)"
          >
            刷新
          </FcButton>

          <span
            v-if="!loggedIn && isConnected && (courses.length > 0 || hadCachedCourses)"
            class="proc-cache-hint"
          >
            本地缓存 ·
            <button
              type="button"
              class="proc-inline-link"
              @click="goToLesson('classroom', 'courses')"
            >
              登录
            </button>
          </span>
        </div>

        <div class="batch-surface">
          <div class="batch-commandbar">
            <div class="batch-commandbar__left">
              <button
                type="button"
                role="checkbox"
                class="fluent-check"
                :class="{
                  'fluent-check--checked': allVisibleSelected,
                  'fluent-check--mixed': someVisibleSelected,
                }"
                :aria-checked="
                  allVisibleSelected ? 'true' : someVisibleSelected ? 'mixed' : 'false'
                "
                aria-label="切换全选未提取课次"
                :disabled="!isConnected || selectableVisibleLessons.length === 0"
                @click="toggleMasterCheckbox"
              >
                <svg
                  v-if="allVisibleSelected"
                  width="12"
                  height="12"
                  viewBox="0 0 12 12"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path d="M2.2 6.2L4.8 8.8L9.8 3.2" />
                </svg>
                <svg
                  v-else-if="someVisibleSelected"
                  width="10"
                  height="10"
                  viewBox="0 0 10 10"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                >
                  <path d="M2 5h6" />
                </svg>
              </button>

              <FcButton
                size="sm"
                variant="ghost"
                :disabled="!isConnected || selectableVisibleLessons.length === 0 || allVisibleSelected"
                @click="selectAllVisible"
              >
                全选
              </FcButton>

              <FcButton
                size="sm"
                variant="ghost"
                :disabled="totalSelectedCount === 0"
                @click="deselectAll"
              >
                全不选
              </FcButton>

              <span class="batch-divider" aria-hidden="true" />

              <span
                class="batch-count"
                :class="{ 'batch-count--active': totalSelectedCount > 0 }"
              >
                <template v-if="!loggedIn">
                  共 {{ visibleLessons.length }} 节
                </template>
                <template v-else-if="visibleLessons.length > 0 && visibleLessons.every(isLessonDone)">
                  全部已提取
                </template>
                <template v-else>
                  已选 {{ visibleSelectedCount }} / {{ selectableVisibleLessons.length }}
                </template>
                <template v-if="otherCoursesSelectedCount > 0">
                  · 共 {{ totalSelectedCount }} 节
                </template>
              </span>
            </div>

            <div class="batch-commandbar__right">
              <FcSwitch v-model="startPaused" label="暂停排队" :disabled="batchExtracting || !isConnected || !loggedIn" />
              <FcSwitch
                v-model="runOcr"
                label="识别课件文字"
                :disabled="!isConnected || !loggedIn"
              />

              <FcButton
                variant="primary"
                size="sm"
                :loading="batchExtracting"
                :disabled="!isConnected || !loggedIn || totalSelectedCount === 0"
                @click="startBatchExtraction"
              >
                {{ totalSelectedCount > 0 ? `批量提取 (${totalSelectedCount})` : '批量提取' }}
              </FcButton>
            </div>
          </div>

          <div v-if="loadingCourses || loadingLessons" class="batch-list">
            <FcEmptyState title="正在加载课次…" />
          </div>

          <div v-else-if="visibleLessons.length > 0" class="batch-list" role="list">
            <div
              v-for="lesson in visibleLessons"
              :key="lesson.id"
              role="listitem"
              class="batch-row"
              :class="{
                'batch-row--running': lessonBatchState(lesson)?.status === 'running',
                'batch-row--queued': lessonBatchState(lesson)?.status === 'queued',
                'batch-row--selected': isLessonSelectable(lesson) && isLessonSelected(lesson.id),
                'batch-row--done': isLessonDone(lesson),
                'batch-row--disabled': !isLessonSelectable(lesson) && !isLessonDone(lesson) && !isLessonBusy(lesson),
              }"
              @click="toggleLesson(lesson)"
            >
              <button
                type="button"
                role="checkbox"
                class="fluent-check"
                :class="{
                  'fluent-check--done': isLessonDone(lesson),
                  'fluent-check--checked': isLessonSelectable(lesson) && isLessonSelected(lesson.id),
                }"
                :disabled="!isLessonSelectable(lesson)"
                :aria-checked="isLessonDone(lesson) || isLessonSelected(lesson.id) ? 'true' : 'false'"
                :aria-label="isLessonDone(lesson) ? `${lesson.title}（已提取）` : `选择 ${lesson.title}`"
                @click.stop="toggleLesson(lesson)"
              >
                <svg
                  v-if="isLessonDone(lesson) || isLessonSelected(lesson.id)"
                  width="12"
                  height="12"
                  viewBox="0 0 12 12"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path d="M2.2 6.2L4.8 8.8L9.8 3.2" />
                </svg>
              </button>

              <div class="batch-row__main">
                <div class="batch-row__top">
                  <span class="batch-row__title">{{ lesson.title }}</span>
                  <FcBadge
                    v-if="lessonBatchState(lesson)?.status === 'running'"
                    tone="primary"
                    size="sm"
                    dot
                    pulse
                  >
                    处理中 · {{ lessonBatchState(lesson)?.progress ?? 0 }}%
                  </FcBadge>
                  <FcBadge
                    v-else-if="lessonBatchState(lesson)?.status === 'queued' && lessonBatchState(lesson)?.asr_status === 'prefetching'"
                    tone="primary"
                    size="sm"
                  >
                    预下载中
                  </FcBadge>
                  <FcBadge
                    v-else-if="lessonBatchState(lesson)?.status === 'queued' && lessonBatchState(lesson)?.asr_status === 'audio_ready'"
                    tone="success"
                    size="sm"
                  >
                    已预下载
                  </FcBadge>
                  <FcBadge
                    v-else-if="lessonBatchState(lesson)?.status === 'queued'"
                    tone="neutral"
                    size="sm"
                  >
                    排队中
                  </FcBadge>
                  <FcBadge
                    v-else-if="lessonBatchState(lesson)?.status === 'failed'"
                    tone="danger"
                    size="sm"
                  >
                    失败
                  </FcBadge>
                  <FcBadge v-else-if="lesson.is_live" tone="danger" size="sm" dot pulse>
                    直播中
                  </FcBadge>
                  <FcBadge v-else-if="!lesson.has_video && !isLessonDone(lesson)" tone="warning" size="sm">
                    暂无录像
                  </FcBadge>
                  <FcBadge v-else-if="lesson.has_summary" tone="primary" size="sm">
                    含总结
                  </FcBadge>
                  <FcBadge v-else-if="isLessonDone(lesson)" tone="success" size="sm">
                    已提取
                  </FcBadge>
                  <FcBadge v-else-if="lesson.has_outputs" tone="warning" size="sm">
                    待补转写
                  </FcBadge>
                </div>
                <span
                  v-if="isLessonBusy(lesson) && formatStageStatus(lessonBatchState(lesson)!)"
                  class="batch-row__live-msg"
                >
                  {{ formatStageStatus(lessonBatchState(lesson)!) }}
                </span>
                <span
                  v-else-if="lessonBatchState(lesson)?.status === 'failed' && lessonBatchState(lesson)?.error"
                  class="batch-row__err-msg"
                >
                  {{ lessonBatchState(lesson)?.error }}
                </span>
                <span v-else-if="lessonMetaText(lesson)" class="batch-row__meta">
                  {{ lessonMetaText(lesson) }}
                </span>
              </div>

              <div class="batch-row__actions" @click.stop>
                <FcButton
                  v-if="lesson.has_outputs || lessonBatchState(lesson)?.status === 'succeeded'"
                  size="sm"
                  variant="ghost"
                  @click="openLessonOutputs(lesson)"
                >
                  查看
                </FcButton>
                <FcButton
                  v-if="lesson.has_outputs || lessonBatchState(lesson)?.status === 'succeeded'"
                  size="sm"
                  variant="secondary"
                  @click="goToLesson('ai_summary', undefined, { courseId: selectedCourseId, lessonId: lesson.id })"
                >
                  AI 总结
                </FcButton>
              </div>

              <div
                v-if="lessonBatchState(lesson)?.status === 'running'"
                class="batch-row__progress"
                aria-hidden="true"
              >
                <i :style="{ width: `${lessonBatchState(lesson)?.progress ?? 0}%` }" />
              </div>
            </div>
          </div>

          <FcEmptyState
            v-else-if="courses.length === 0"
            title="当前学期暂无课程"
            description="可切换其他学期或点击刷新重新获取。"
          />

          <FcEmptyState
            v-else-if="lessons.length > 0"
            title="没有匹配的课次"
            description="调整筛选条件以查看其他课次。"
          >
            <template #action>
              <FcButton
                size="sm"
                variant="secondary"
                @click="lessonQuery = ''; onlyUnprocessed = false"
              >
                重置筛选
              </FcButton>
            </template>
          </FcEmptyState>

          <FcEmptyState
            v-else
            title="该课程暂无课次"
          />

          <div v-if="otherCoursesSelectedCount > 0" class="cross-course-bar">
            <span>另已跨课程选择 {{ otherCoursesSelectedCount }} 个课次，将随本次批量任务一并提取</span>
            <FcButton size="sm" variant="ghost" @click="deselectAll">
              清空全部
            </FcButton>
          </div>
        </div>
      </template>
    </section>

    <!-- Single Lesson Reader Workspace -->
    <section v-else class="reader-section">
      <FcExpander title="按编号定位课次">
        <div class="lesson-lookup" style="border: none; background: transparent; padding: 0;">
          <form class="lesson-form" @submit.prevent="fetchOutputs">
            <label class="field">
              <span class="field__label">课程编号</span>
              <input
                v-model="courseId"
                class="fluent-input fluent-input--mono"
                type="text"
                placeholder="输入课程编号"
                autocomplete="off"
              />
            </label>

            <label class="field">
              <span class="field__label">课次编号</span>
              <input
                v-model="lessonId"
                class="fluent-input fluent-input--mono"
                type="text"
                placeholder="输入课次编号"
                autocomplete="off"
              />
            </label>

            <FcButton
              type="submit"
              variant="secondary"
              :loading="loadingOutputs"
              :disabled="!canSubmitLesson"
            >
              读取输出
            </FcButton>

            <FcButton
              type="button"
              variant="primary"
              :loading="extracting"
              :disabled="!canExtractLesson"
              @click="startExtraction"
            >
              提取文字
            </FcButton>
          </form>

          <div v-if="recentLessons.length > 0" class="recent-bar">
            <span class="recent-bar__label">最近访问</span>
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
        </div>
      </FcExpander>

      <div v-if="outputsData" class="reader-head">
        <h2 class="reader-head__title">
          {{ outputsData.course_title }} · {{ outputsData.lesson_title }}
        </h2>
        <div class="reader-actions">
          <FcButton size="sm" variant="ghost" @click="goToLesson('classroom')">返回课程</FcButton>
          <FcButton size="sm" variant="ghost" @click="goToLesson('classroom', 'downloads')">本地文件</FcButton>
          <FcButton
            v-if="orderedDocKeys.includes('combined.md')"
            size="sm"
            variant="secondary"
            :disabled="summarizing"
            @click="startSummary"
          >
            生成总结
          </FcButton>
          <FcButton size="sm" variant="primary" @click="goToLesson('ai_summary')">AI 总结</FcButton>
          <FcButton
            size="sm"
            variant="ghost"
            :loading="loadingOutputs"
            @click="fetchOutputs"
          >
            刷新
          </FcButton>
        </div>
      </div>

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
            <span>{{ formatBytes(activeRecord.size_bytes) }}</span>
            <span>更新于 {{ formatDateTime(activeRecord.modified_at) }}</span>
            <span>{{ activeStats.chars }} 字</span>
          </div>

          <div class="reader-actions">
            <FcButton
              v-if="isActiveMarkdown"
              size="sm"
              variant="ghost"
              @click="viewMode = viewMode === 'rendered' ? 'raw' : 'rendered'"
            >
              {{ viewMode === 'rendered' ? '源码' : '阅读' }}
            </FcButton>

            <FcButton
              size="sm"
              variant="secondary"
              :disabled="!activeContent"
              @click="copyActiveDocument"
            >
              {{ copiedFilename === activeDocKey ? '已复制 ✓' : '复制全文' }}
            </FcButton>

            <FcButton
              size="sm"
              variant="primary"
              :loading="downloading"
              :disabled="!isConnected"
              @click="downloadActiveDocument"
            >
              下载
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
        title="暂无提取结果"
      >
        <template #action>
          <FcButton
            variant="primary"
            :loading="extracting"
            :disabled="!canExtractLesson"
            @click="startExtraction"
          >
            提取文字
          </FcButton>
        </template>
      </FcEmptyState>

      <FcEmptyState
        v-else
        title="未选择课次"
        description="在「批量处理」中点击已提取课次的「查看」，或展开上方定位栏。"
      />
    </section>
  </main>
</template>
