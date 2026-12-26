<script setup lang="ts">
import type { PluginUiClient, SignedMedia } from '@fuckclassroom/plugin-ui-sdk'
import {
  FcBadge,
  FcBanner,
  FcButton,
  FcCard,
  FcEmptyState,
  FcSearchInput,
} from '@fuckclassroom/ui-kit'
import { computed, ref, watch } from 'vue'
import {
  extractErrorMessage,
  signDownloadMedia,
  startLessonDownloadAll,
  startLessonResourceDownload,
} from '../services/classroomApi'
import type {
  CourseDetailResponse,
  DownloadedFileItem,
  LessonItem,
  LessonResourceItem,
  SessionStatus,
  TaskSummary,
} from '../types/classroom'
import {
  formatDuration,
  formatFileSize,
  formatTimeRange,
  inferFileCategory,
  resourceKindLabel,
  resourceKindTone,
} from '../utils/format'
import ReplaySlides from './ReplaySlides.vue'
import LiveHlsPlayer from './LiveHlsPlayer.vue'

const props = defineProps<{
  client: PluginUiClient | null
  session?: SessionStatus | null
  detail: CourseDetailResponse | null
  initialLessonId: string | null
  downloadedFiles: DownloadedFileItem[]
  loading: boolean
  error: string | null
}>()

const emit = defineEmits<{
  (e: 'back'): void
  (e: 'refresh'): void
  (e: 'open-downloads'): void
  (e: 'auth-login'): void
  (e: 'task-started', task: TaskSummary): void
  (e: 'notify', payload: { tone: 'info' | 'success' | 'warning' | 'danger'; title: string; detail?: string }): void
}>()

const isOffline = computed(() => Boolean(props.session && !props.session.is_logged_in))
const isLoggingIn = computed(() => Boolean(props.session?.is_logging_in))

const lessonSearch = ref('')
const lessonFilter = ref<'all' | 'live' | 'downloadable'>('all')
const selectedLessonId = ref<string | null>(null)
const userSelected = ref(false)
const selectedResourceIds = ref<string[]>([])
const downloadingKey = ref<string | null>(null)
const recentStartedTask = ref<TaskSummary | null>(null)
const extracting = ref(false)

// Local signed media playback state for recorded/downloaded lessons
const selectedLocalPath = ref<string>('')
const signedLocalMedia = ref<SignedMedia | null>(null)
const signingLocal = ref(false)
const localSignError = ref<string | null>(null)

const lessons = computed<LessonItem[]>(() => props.detail?.lessons ?? [])

const filteredLessons = computed(() => {
  const q = lessonSearch.value.trim().toLowerCase()
  return lessons.value.filter((lesson) => {
    if (lessonFilter.value === 'live' && !lesson.is_live) return false
    if (
      lessonFilter.value === 'downloadable'
      && !lesson.resources.some((r) => r.is_downloadable)
    ) {
      return false
    }
    if (!q) return true
    return (
      lesson.title.toLowerCase().includes(q)
      || lesson.lecturer.toLowerCase().includes(q)
      || lesson.room_name.toLowerCase().includes(q)
      || lesson.start_at.toLowerCase().includes(q)
    )
  })
})

const currentLesson = computed<LessonItem | null>(() => {
  if (!lessons.value.length) return null
  if (selectedLessonId.value) {
    const found = lessons.value.find((item) => item.id === selectedLessonId.value)
    if (found) return found
  }
  return lessons.value[0] ?? null
})

const downloadableResources = computed<LessonResourceItem[]>(() =>
  (currentLesson.value?.resources ?? []).filter((r) => r.is_downloadable),
)

const extractAction = computed(() =>
  currentLesson.value?.actions.find((a) => a.rpc_method === 'classroom.extract_lesson') ?? null,
)

const canOpenAiSummary = computed(() =>
  props.detail?.ai_summary_enabled !== false
  && (Boolean(props.detail?.ai_summary_enabled) || Boolean(extractAction.value)),
)

const onlineRecording = computed(() => currentLesson.value?.resources.find(r => r.kind === 'video' && r.url)?.url)
const matchingLocalMedia = computed(() => {
  const keys = new Set(currentLesson.value?.resources.map(r => r.recording_key).filter(Boolean))
  return props.downloadedFiles.filter(file => {
    const key = /^录像_\d+_([0-9a-f]{24})\.mp4$/i.exec(file.name)?.[1]
    return key && keys.has(key)
  })
})

const selectedLocalFile = computed<DownloadedFileItem | null>(() => {
  if (!matchingLocalMedia.value.length) return null
  return (
    matchingLocalMedia.value.find((f) => f.relative_path === selectedLocalPath.value)
    ?? matchingLocalMedia.value[0]
    ?? null
  )
})

const selectedLocalCategory = computed(() =>
  selectedLocalFile.value ? inferFileCategory(selectedLocalFile.value.name) : 'other',
)

function downloadableCount(lesson: LessonItem): number {
  return lesson.resources.filter((r) => r.is_downloadable).length
}

function toggleResource(resourceId: string): void {
  if (selectedResourceIds.value.includes(resourceId)) {
    selectedResourceIds.value = selectedResourceIds.value.filter((id) => id !== resourceId)
  } else {
    selectedResourceIds.value = [...selectedResourceIds.value, resourceId]
  }
}

function toggleSelectAllDownloadable(): void {
  const allIds = downloadableResources.value.map((r) => r.id)
  if (allIds.length > 0 && selectedResourceIds.value.length === allIds.length) {
    selectedResourceIds.value = []
  } else {
    selectedResourceIds.value = allIds
  }
}

let signSequence = 0
async function signSelectedLocalFile(): Promise<void> {
  const sequence = ++signSequence
  signedLocalMedia.value = null
  localSignError.value = null
  if (!props.client || !selectedLocalFile.value) return

  const category = inferFileCategory(selectedLocalFile.value.name)
  const purpose = category === 'audio' ? 'audio' : 'video'

  signingLocal.value = true
  try {
    const media = await signDownloadMedia(
      props.client,
      selectedLocalFile.value.relative_path,
      purpose,
    )
    if (sequence === signSequence) signedLocalMedia.value = media
  } catch (error) {
    if (sequence !== signSequence) return
    localSignError.value = extractErrorMessage(error, '无法签发本地媒体播放地址')
  } finally {
    if (sequence === signSequence) signingLocal.value = false
  }
}

async function revealSelectedLocalFile(): Promise<void> {
  if (!props.client || !selectedLocalFile.value) return
  try {
    await props.client.apiFetch('downloads/local/reveal', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ relative_path: selectedLocalFile.value.relative_path }),
    })
  } catch (error) {
    emit('notify', {
      tone: 'danger',
      title: '无法打开本地文件夹',
      detail: extractErrorMessage(error),
    })
  }
}

async function handleDownloadSingle(resource: LessonResourceItem): Promise<void> {
  if (!props.client || !props.detail || !currentLesson.value) return
  downloadingKey.value = `single:${resource.id}`
  try {
    const res = await startLessonResourceDownload(
      props.client,
      props.detail.course.id,
      currentLesson.value.id,
      resource,
    )
    recentStartedTask.value = res.task
    emit('task-started', res.task)
    emit('notify', {
      tone: 'success',
      title: `已提交下载任务：${resource.title || resourceKindLabel(resource.kind)}`,
      detail: `任务编号 ${res.task.id}，下载完成后可在「文件管理」中播放或导出。`,
    })
  } catch (error) {
    emit('notify', {
      tone: 'danger',
      title: '启动下载失败',
      detail: extractErrorMessage(error),
    })
  } finally {
    downloadingKey.value = null
  }
}

async function handleDownloadSelected(): Promise<void> {
  if (!props.client || !props.detail || !currentLesson.value) return
  const chosen = downloadableResources.value.filter((r) =>
    selectedResourceIds.value.includes(r.id),
  )
  if (chosen.length === 0) return

  if (chosen.length === downloadableResources.value.length && chosen.length > 1) {
    await handleDownloadAll()
    return
  }

  downloadingKey.value = 'selected'
  try {
    let lastTask: TaskSummary | null = null
    for (const resource of chosen) {
      const res = await startLessonResourceDownload(
        props.client,
        props.detail.course.id,
        currentLesson.value.id,
        resource,
      )
      lastTask = res.task
      emit('task-started', res.task)
    }
    if (lastTask) {
      recentStartedTask.value = lastTask
    }
    emit('notify', {
      tone: 'success',
      title: `已创建 ${chosen.length} 项课次资源下载任务`,
      detail: '后台任务正在排队/下载中，完成后会自动出现在「文件管理」。',
    })
  } catch (error) {
    emit('notify', {
      tone: 'danger',
      title: '批量下载提交失败',
      detail: extractErrorMessage(error),
    })
  } finally {
    downloadingKey.value = null
  }
}

async function handleDownloadAll(): Promise<void> {
  if (!props.client || !props.detail || !currentLesson.value) return
  downloadingKey.value = 'all'
  try {
    const res = await startLessonDownloadAll(
      props.client,
      props.detail.course.id,
      currentLesson.value.id,
    )
    recentStartedTask.value = res.task
    emit('task-started', res.task)
    emit('notify', {
      tone: 'success',
      title: `已启动整节下载：${currentLesson.value.title}`,
      detail: `任务编号 ${res.task.id}（包含当前课次全部可下载资源）。`,
    })
  } catch (error) {
    emit('notify', {
      tone: 'danger',
      title: '启动全部下载失败',
      detail: extractErrorMessage(error),
    })
  } finally {
    downloadingKey.value = null
  }
}

async function viewOutputs() {
  if (!props.client || !props.detail || !currentLesson.value) return
  try {
    await props.client.apiFetch('_navigate', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({target:'processing', course_id:props.detail.course.id, lesson_id:currentLesson.value.id}),
    })
  } catch (error) {
    emit('notify', {tone:'danger', title:'打开结果失败', detail:extractErrorMessage(error)})
  }
}

async function viewAiSummary(): Promise<void> {
  if (!props.client || !props.detail || !currentLesson.value) return
  try {
    await props.client.apiFetch('_navigate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        target: 'ai_summary',
        course_id: props.detail.course.id,
        lesson_id: currentLesson.value.id,
      }),
    })
  } catch (error) {
    emit('notify', { tone: 'danger', title: '打开 AI 总结失败', detail: extractErrorMessage(error) })
  }
}

async function handleExtractRpc(): Promise<void> {
  if (!props.client || !props.detail || !currentLesson.value || !extractAction.value || !onlineRecording.value) return
  extracting.value = true
  try {
    const result = await props.client.rpc<{ task: TaskSummary }>(extractAction.value.rpc_method, {
      course_id: props.detail.course.id,
      lesson_id: currentLesson.value.id,
    })
    emit('task-started', result.task)
    emit('notify', {
      tone: 'success',
      title: '已启动文字提取',
      detail: `已向 processing 插件发送课次「${currentLesson.value.title}」的提取请求。`,
    })
  } catch (error) {
    emit('notify', {
      tone: 'warning',
      title: '文字提取未能启动',
      detail: extractErrorMessage(error),
    })
  } finally {
    extracting.value = false
  }
}

watch(
  () => [props.detail?.course.id, props.initialLessonId, lessons.value.length] as const,
  ([, targetLessonId]) => {
    if (!lessons.value.length) {
      selectedLessonId.value = null
      return
    }
    if (!userSelected.value && targetLessonId && lessons.value.some((l) => l.id === targetLessonId)) {
      selectedLessonId.value = targetLessonId
      return
    }
    if (selectedLessonId.value && lessons.value.some((l) => l.id === selectedLessonId.value)) {
      return
    }
    const firstLive = lessons.value.find((l) => l.is_live)
    selectedLessonId.value = firstLive?.id ?? lessons.value[0]?.id ?? null
  },
  { immediate: true },
)

watch(
  currentLesson,
  (lesson) => {
    recentStartedTask.value = null
    selectedResourceIds.value = lesson
      ? lesson.resources.filter((r) => r.is_downloadable).map((r) => r.id)
      : []
  },
  { immediate: true },
)

watch(
  () => [currentLesson.value?.id, matchingLocalMedia.value.map((f) => f.relative_path).join('|')] as const,
  () => {
    const first = matchingLocalMedia.value[0]
    if (!first) {
      ++signSequence
      signingLocal.value = false
      selectedLocalPath.value = ''
      signedLocalMedia.value = null
      return
    }
    if (!matchingLocalMedia.value.some((f) => f.relative_path === selectedLocalPath.value)) {
      selectedLocalPath.value = first.relative_path
    }
    if (!currentLesson.value?.is_live) {
      void signSelectedLocalFile()
    }
  },
  { immediate: true },
)

watch(selectedLocalPath, () => {
  if (!currentLesson.value?.is_live && selectedLocalFile.value) {
    void signSelectedLocalFile()
  }
})
</script>

<template>
  <div class="cr-stack">
    <!-- Empty State when no course has been picked yet -->
    <FcCard v-if="!detail && !loading && !error">
      <FcEmptyState
        title="尚未选择课程"
      >
        <template #action>
          <FcButton variant="primary" @click="emit('back')">前往课程列表</FcButton>
        </template>
      </FcEmptyState>
    </FcCard>

    <!-- Error State -->
    <FcBanner
      v-else-if="error && !detail"
      :tone="isOffline ? 'info' : 'danger'"
      :title="isOffline ? error : '加载课程详情失败'"
    >
      <template v-if="!isOffline">{{ error }}</template>
      <template #action>
        <div class="cr-inline-actions">
          <FcButton variant="secondary" size="sm" @click="emit('back')">返回列表</FcButton>
          <FcButton v-if="isOffline" variant="primary" size="sm" :disabled="isLoggingIn" @click="emit('auth-login')">
            {{ isLoggingIn ? '登录中…' : '立即登录' }}
          </FcButton>
          <FcButton v-else variant="primary" size="sm" @click="emit('refresh')">重新加载</FcButton>
        </div>
      </template>
    </FcBanner>

    <!-- Course Detail Split Workspace -->
    <template v-else>
      <FcBanner
        v-if="isOffline"
        tone="info"
        :title="isLoggingIn ? '正在登录，当前显示本地缓存' : '当前显示本地缓存，在线下载与直播需先登录'"
      >
        <template v-if="!isLoggingIn" #action>
          <FcButton variant="primary" size="sm" @click="emit('auth-login')">立即登录</FcButton>
        </template>
      </FcBanner>
      <FcBanner v-if="error" tone="warning" title="更新失败，当前显示上次的课次" />
      <!-- Course Sub-header -->
      <section class="cr-detail-header">
        <div class="cr-detail-header__left">
          <FcButton variant="ghost" size="sm" @click="emit('back')">
            <template #icon>
              <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                <path d="M10.5 3.5L6 8l4.5 4.5" />
              </svg>
            </template>
            返回课程
          </FcButton>
          <div class="cr-detail-header__info">
            <h2 class="cr-detail-header__title">
              {{ detail?.course.title || '正在加载课程…' }}
            </h2>
            <div v-if="detail" class="cr-detail-header__meta">
              <span>教师：{{ detail.course.teacher || '未标注' }}</span>
              <span v-if="detail.course.type">{{ detail.course.type }}</span>
              <span class="fc-tabular">共 {{ lessons.length }} 节</span>
            </div>
          </div>
        </div>
        <FcButton
          variant="secondary"
          size="sm"
          :disabled="isOffline"
          :title="isOffline ? '请先登录课程录播' : undefined"
          :loading="loading"
          @click="emit('refresh')"
        >
          刷新课次
        </FcButton>
      </section>

      <div class="cr-detail-split">
        <!-- Left Sidebar: Lesson List -->
        <aside class="cr-lesson-sidebar" aria-label="课次列表">
          <div class="cr-lesson-sidebar__tools">
            <FcSearchInput
              v-model="lessonSearch"
              placeholder="筛选课次名称、主讲或时间…"
              :debounce="120"
            />
            <div class="cr-mini-filters">
              <button
                type="button"
                class="cr-chip-btn"
                :class="{ 'cr-chip-btn--active': lessonFilter === 'all' }"
                @click="lessonFilter = 'all'"
              >
                全部 ({{ lessons.length }})
              </button>
              <button
                type="button"
                class="cr-chip-btn"
                :class="{ 'cr-chip-btn--active': lessonFilter === 'live' }"
                @click="lessonFilter = 'live'"
              >
                直播
              </button>
              <button
                type="button"
                class="cr-chip-btn"
                :class="{ 'cr-chip-btn--active': lessonFilter === 'downloadable' }"
                @click="lessonFilter = 'downloadable'"
              >
                可下载
              </button>
            </div>
          </div>

          <div v-if="loading && lessons.length === 0" class="cr-lesson-list">
            <div v-for="n in 5" :key="n" class="cr-skeleton-row" aria-hidden="true" />
          </div>

          <FcEmptyState
            v-else-if="filteredLessons.length === 0"
            title="没有匹配的课次"
            compact
          />

          <ul v-else class="cr-lesson-list" role="listbox" aria-label="选择课次">
            <li
              v-for="lesson in filteredLessons"
              :key="lesson.id"
              role="option"
              :aria-selected="currentLesson?.id === lesson.id"
            >
              <button
                type="button"
                class="cr-lesson-item"
                :class="{ 'cr-lesson-item--active': currentLesson?.id === lesson.id }"
                @click="userSelected = true; selectedLessonId = lesson.id"
              >
                <div class="cr-lesson-item__top">
                  <span class="cr-lesson-item__date fc-tabular">
                    {{ (lesson.start_at || '').slice(0, 16) || '时间待定' }}
                  </span>
                  <FcBadge
                    v-if="lesson.is_live"
                    tone="success"
                    dot
                    pulse
                    size="sm"
                  >
                    直播中
                  </FcBadge>
                  <FcBadge
                    v-else-if="lesson.status_label"
                    tone="neutral"
                    size="sm"
                  >
                    {{ lesson.status_label }}
                  </FcBadge>
                </div>

                <div class="cr-lesson-item__title">{{ lesson.title }}</div>
                <span v-if="lesson.transcribed">已转写</span>
                <span v-else-if="lesson.resources.some(r => r.kind === 'transcript' && r.is_downloadable)">平台转写</span>

                <div class="cr-lesson-item__foot">
                  <span>{{ lesson.lecturer || lesson.room_name || '课堂录播' }}</span>
                  <span class="fc-tabular">
                    {{ downloadableCount(lesson) }} 项可下载
                  </span>
                </div>
              </button>
            </li>
          </ul>
        </aside>

        <!-- Right Main Workspace: Player + Resources -->
        <main class="cr-lesson-main">
          <FcCard v-if="!currentLesson">
            <FcEmptyState title="请从左侧选择一节课次" compact />
          </FcCard>

          <template v-else>
            <!-- Lesson Summary Header Card -->
            <FcCard>
              <template #header>
                <div class="cr-lesson-head">
                  <div class="cr-lesson-head__title-row">
                    <h3 class="cr-lesson-head__title">{{ currentLesson.title }}</h3>
                    <FcBadge
                      v-if="currentLesson.is_live"
                      tone="success"
                      dot
                      pulse
                      size="sm"
                    >
                      正在直播
                    </FcBadge>
                    <FcBadge
                      v-else-if="currentLesson.status_label"
                      tone="primary"
                      size="sm"
                    >
                      {{ currentLesson.status_label }}
                    </FcBadge>
                  </div>
                  <div class="cr-lesson-head__meta">
                    <span class="fc-tabular">{{ formatTimeRange(currentLesson.start_at, currentLesson.end_at) }}</span>
                    <span v-if="currentLesson.lecturer">主讲：{{ currentLesson.lecturer }}</span>
                    <span v-if="currentLesson.room_name">教室：{{ currentLesson.room_name }}</span>
                    <span v-if="currentLesson.duration_seconds">
                      时长：{{ formatDuration(currentLesson.duration_seconds) }}
                    </span>
                  </div>
                </div>
              </template>

              <!-- Live HLS + PPT Workspace -->
              <LiveHlsPlayer
                v-if="currentLesson.is_live && !isOffline && client && detail"
                :client="client"
                :course-id="detail.course.id"
                :lesson-id="currentLesson.id"
                 :lesson-title="currentLesson.title"
                :scan-enabled="currentLesson.actions.some(a => a.id === 'scan')"
              />

              <!-- Recorded / Local Downloaded Media Player -->
              <div v-else class="replay-grid">
                <div class="cr-local-player">
                <template v-if="selectedLocalFile">
                  <div class="cr-local-player__bar">
                    <div class="cr-local-player__meta">
                      <FcBadge tone="primary" size="sm">本地录播播放</FcBadge>
                      <span class="cr-local-player__name">{{ selectedLocalFile.name }}</span>
                      <span class="cr-muted-count fc-tabular">{{ selectedLocalFile.size_label }}</span>
                    </div>
                    <div class="cr-local-player__controls">
                      <select
                        v-if="matchingLocalMedia.length > 1"
                        v-model="selectedLocalPath"
                        class="cr-select cr-select--compact"
                        aria-label="切换本地已下载音视频"
                      >
                        <option
                          v-for="file in matchingLocalMedia"
                          :key="file.relative_path"
                          :value="file.relative_path"
                        >
                          {{ file.name }} ({{ file.size_label }})
                        </option>
                      </select>
                      <FcButton
                        variant="ghost"
                        size="sm"
                        @click="revealSelectedLocalFile"
                      >
                        在文件夹中打开
                      </FcButton>
                      <FcButton
                        variant="ghost"
                        size="sm"
                        :loading="signingLocal"
                        @click="signSelectedLocalFile"
                      >
                        重新加载
                      </FcButton>
                    </div>
                  </div>

                  <FcBanner v-if="localSignError" tone="danger" title="无法播放文件">
                    {{ localSignError }}
                  </FcBanner>

                  <div v-else-if="signedLocalMedia" class="cr-video-frame">
                    <video
                      v-if="selectedLocalCategory === 'video'"
                      :key="signedLocalMedia.fullUrl"
                      :src="signedLocalMedia.fullUrl"
                      class="cr-video-el"
                      controls
                      playsinline
                    />
                    <div v-else class="cr-audio-stage">
                      <audio
                        :key="signedLocalMedia.fullUrl"
                        :src="signedLocalMedia.fullUrl"
                        controls
                        class="cr-audio-el"
                      />
                    </div>
                  </div>
                  <div v-else class="cr-video-frame cr-video-frame--placeholder">
                    <span class="fc-spinner" />
                    <span>正在准备播放…</span>
                  </div>
                </template>
                <template v-else-if="!isOffline && onlineRecording">
                  <a :href="onlineRecording" target="_blank" rel="noopener noreferrer">新窗口打开录像</a>
                  <video :key="onlineRecording" controls preload="metadata" class="cr-video-el" :src="onlineRecording" />
                </template>

                <FcEmptyState
                  v-else-if="isOffline"
                  title="未下载本地录像"
                  compact
                >
                  <template #action>
                    <div class="cr-inline-actions">
                      <FcButton variant="primary" size="sm" :disabled="isLoggingIn" @click="emit('auth-login')">
                        {{ isLoggingIn ? '登录中…' : '立即登录' }}
                      </FcButton>
                      <FcButton variant="secondary" size="sm" @click="emit('open-downloads')">
                        查看已下载文件
                      </FcButton>
                    </div>
                  </template>
                </FcEmptyState>

                <FcEmptyState
                  v-else
                  :title="loading ? '正在查询录像…' : error ? '未能确认录像状态' : '暂无可播放录像'"
                  compact
                >
                  <template #action>
                    <div class="cr-inline-actions">
                      <FcButton
                        v-if="downloadableResources.length > 0"
                        variant="primary"
                        size="sm"
                        :loading="downloadingKey === 'all'"
                        @click="handleDownloadAll"
                      >
                        下载全部资源
                      </FcButton>
                      <FcButton variant="secondary" size="sm" @click="emit('open-downloads')">
                        查看已下载文件
                      </FcButton>
                    </div>
                  </template>
                </FcEmptyState>
                </div>
                <ReplaySlides v-if="client && detail && currentLesson.resources.some(r => r.kind === 'ppt')"
                  :key="`${detail.course.id}/${currentLesson.id}/${session?.is_logged_in ? 1 : 0}`" :client="client"
                  :course-id="detail.course.id" :lesson-id="currentLesson.id" />
              </div>
            </FcCard>

            <!-- Task Started Confirmation Banner -->
            <FcBanner
              v-if="recentStartedTask"
              tone="success"
              :title="`下载任务已创建 · ${recentStartedTask.title}`"
              dismissible
              @dismiss="recentStartedTask = null"
            >
              任务编号：<code class="cr-code">{{ recentStartedTask.id }}</code>，下载完成后可直接在「文件管理」播放预览或导出。
              <template #action>
                <FcButton variant="secondary" size="sm" @click="emit('open-downloads')">
                  前往文件管理
                </FcButton>
              </template>
            </FcBanner>

            <!-- Lesson Resources & Download Actions Card -->
            <FcCard
              title="课次资源"
              :subtitle="`共 ${currentLesson.resources.length} 项`"
            >
              <template #actions>
                <div class="cr-inline-actions">
                  <FcButton v-if="extractAction" variant="secondary" size="sm" @click="viewOutputs">查看提取结果</FcButton>
                  <FcButton v-if="canOpenAiSummary" variant="secondary" size="sm" @click="viewAiSummary">AI 总结</FcButton>
                  <FcButton
                    v-if="extractAction"
                    :disabled="isOffline || !onlineRecording"
                    variant="ghost"
                    size="sm"
                    :loading="extracting"
                    @click="handleExtractRpc"
                  >
                    {{ extractAction.label }}
                  </FcButton>
                  <FcButton
                    v-if="downloadableResources.length > 0"
                    variant="secondary"
                    size="sm"
                    :disabled="isOffline || selectedResourceIds.length === 0 || downloadingKey !== null"
                    :loading="downloadingKey === 'selected'"
                    @click="handleDownloadSelected"
                  >
                    下载选中 ({{ selectedResourceIds.length }})
                  </FcButton>
                  <FcButton
                    v-if="downloadableResources.length > 0"
                    variant="primary"
                    size="sm"
                    :disabled="isOffline || downloadingKey !== null"
                    :loading="downloadingKey === 'all'"
                    @click="handleDownloadAll"
                  >
                    全部下载
                  </FcButton>
                </div>
              </template>

              <FcEmptyState
                v-if="currentLesson.resources.length === 0"
                :title="loading ? '正在查询资源…' : error ? '未能更新资源' : '本课次暂无可用资源'"
                compact
              />

              <div v-else class="cr-resource-list">
                <div v-if="downloadableResources.length > 1" class="cr-resource-select-bar">
                  <label class="cr-checkbox-label">
                    <input
                      type="checkbox"
                      :disabled="isOffline"
                      :checked="selectedResourceIds.length === downloadableResources.length"
                      :indeterminate="
                        selectedResourceIds.length > 0
                        && selectedResourceIds.length < downloadableResources.length
                      "
                      @change="toggleSelectAllDownloadable"
                    />
                    <span>全选可下载资源 ({{ selectedResourceIds.length }}/{{ downloadableResources.length }})</span>
                  </label>
                  <span class="cr-muted-hint">
                    本地媒体 {{ matchingLocalMedia.length }} 个 · {{ formatFileSize(matchingLocalMedia.reduce((acc, f) => acc + f.size_bytes, 0)) }}
                  </span>
                </div>

                <div
                  v-for="resource in currentLesson.resources"
                  :key="resource.id"
                  class="cr-resource-row"
                  :class="{ 'cr-resource-row--muted': !resource.is_downloadable }"
                >
                  <div class="cr-resource-row__left">
                    <input
                      v-if="resource.is_downloadable"
                      type="checkbox"
                      :disabled="isOffline"
                      :checked="selectedResourceIds.includes(resource.id)"
                      :aria-label="`选择 ${resource.title || resourceKindLabel(resource.kind)}`"
                      @change="toggleResource(resource.id)"
                    />
                    <span v-else class="cr-checkbox-spacer" aria-hidden="true" />

                    <FcBadge :tone="resourceKindTone(resource.kind)" size="sm">
                      {{ resourceKindLabel(resource.kind) }}
                    </FcBadge>

                    <div class="cr-resource-row__info">
                      <span class="cr-resource-row__title">
                        {{ resource.title || resourceKindLabel(resource.kind) }}
                      </span>
                      <span class="cr-resource-row__meta">
                        <template v-if="resource.file_type">{{ resource.file_type.toUpperCase() }}</template>
                        <template v-if="resource.file_type && resource.status"> · </template>
                        <template v-if="resource.status">{{ resource.status }}</template>
                        <template v-if="!resource.is_downloadable">
                          {{ resource.file_type || resource.status ? ' · ' : '' }}暂不可下载
                        </template>
                      </span>
                    </div>
                  </div>

                  <div class="cr-resource-row__right">
                    <FcButton
                      v-if="resource.is_downloadable"
                      variant="secondary"
                      size="sm"
                      :disabled="isOffline || downloadingKey !== null"
                      :loading="downloadingKey === `single:${resource.id}`"
                      @click="handleDownloadSingle(resource)"
                    >
                      下载
                    </FcButton>
                    <FcBadge v-else tone="neutral" size="sm">不可下载</FcBadge>
                  </div>
                </div>
              </div>
            </FcCard>
          </template>
        </main>
      </div>
    </template>
  </div>
</template>

<style scoped>
.replay-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,340px),1fr)); gap:12px }
.replay-grid > * { min-width:0 }
.cr-video-el { width:100% }
</style>
