<script setup lang="ts">
import { PluginApiError } from '@fuckclassroom/plugin-ui-sdk'
import { FcBanner, FcButton, FcCard } from '@fuckclassroom/ui-kit'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import ClassroomHeader from './components/ClassroomHeader.vue'
import CourseDetailView from './components/CourseDetailView.vue'
import CoursesView from './components/CoursesView.vue'
import DownloadsView from './components/DownloadsView.vue'
import { usePluginClient } from './composables/usePluginClient'
import { createCourseDetailLoader } from './services/courseDetailLoader'
import {
  extractErrorMessage,
  fetchCourseDetail,
  fetchDownloads,
  fetchOverview,
  fetchTaskStatus,
  fetchTerms,
  triggerAuthLogin,
  triggerAuthLogout,
  triggerAuthVerify,
} from './services/classroomApi'
import type {
  CourseDetailResponse,
  CourseItem,
  DownloadedFileItem,
  FileSummary,
  LiveLessonItem,
  NoticeBanner,
  SessionStatus,
  TaskSummary,
  TermItem,
  WorkspaceTabId,
} from './types/classroom'

const {
  client,
  mode,
  theme,
  statusDetail,
  connect,
  toggleStandaloneTheme,
} = usePluginClient()

const activeTab = ref<WorkspaceTabId>('courses')
const notices = ref<NoticeBanner[]>([])
const noticeTimers = new Map<number, number>()
let noticeCounter = 0

// Overview & Terms state
const session = ref<SessionStatus | null>(null)
const terms = ref<TermItem[]>([])
const selectedTermId = ref<string>('')
const courses = ref<CourseItem[]>([])
const liveLessons = ref<LiveLessonItem[]>([])
const recentTasks = ref<TaskSummary[]>([])
const runningTaskCount = ref(0)
const completedTaskCount = ref(0)
const fileSummary = ref<FileSummary>({ count: 0, size_bytes: 0 })
const courseError = ref<string | null>(null)
const liveError = ref<string | null>(null)
const overviewFromCache = ref(false)
const cacheUpdatedAt = ref<string | null>(null)
const overviewLoading = ref(false)
const authBusy = ref<'login' | 'verify' | 'logout' | null>(null)

// Course Detail state
const selectedCourseId = ref<string | null>(null)
const pendingLessonId = ref<string | null>(null)
const courseDetail = ref<CourseDetailResponse | null>(null)
const detailLoading = ref(false)
const detailError = ref<string | null>(null)

// Downloads state
const downloadedFiles = ref<DownloadedFileItem[]>([])
const downloadsAiSummaryEnabled = ref(true)
const downloadsLoading = ref(false)
const downloadsError = ref<string | null>(null)

const isConnected = computed(() => mode.value === 'connected' && client.value !== null)

const selectedTerm = computed<TermItem | null>(() => {
  if (!selectedTermId.value) return null
  return terms.value.find((t) => t.id === selectedTermId.value) ?? null
})

const isRefreshing = computed(
  () => overviewLoading.value || detailLoading.value || downloadsLoading.value,
)

function pushNotice(payload: {
  tone: NoticeBanner['tone']
  title: string
  detail?: string
}): void {
  const existing = notices.value.find(
    (item) =>
      item.tone === payload.tone &&
      item.title === payload.title &&
      (item.detail ?? '') === (payload.detail ?? ''),
  )
  if (existing) {
    const prevTimer = noticeTimers.get(existing.id)
    if (prevTimer !== undefined) window.clearTimeout(prevTimer)
    noticeTimers.set(
      existing.id,
      window.setTimeout(() => dismissNotice(existing.id), 6000),
    )
    return
  }

  const id = ++noticeCounter
  const next = [{ id, ...payload }, ...notices.value]
  while (next.length > 3) {
    const dropped = next.pop()
    if (dropped) {
      const droppedTimer = noticeTimers.get(dropped.id)
      if (droppedTimer !== undefined) {
        window.clearTimeout(droppedTimer)
        noticeTimers.delete(dropped.id)
      }
    }
  }
  notices.value = next
  noticeTimers.set(
    id,
    window.setTimeout(() => dismissNotice(id), 6000),
  )
}

function dismissNotice(id: number): void {
  const timer = noticeTimers.get(id)
  if (timer !== undefined) {
    window.clearTimeout(timer)
    noticeTimers.delete(id)
  }
  notices.value = notices.value.filter((item) => item.id !== id)
}

async function loadOverview(options: { refresh?: boolean; termId?: string } = {}): Promise<boolean> {
  if (!client.value) return false
  overviewLoading.value = true
  try {
    const prevTermId = selectedTermId.value
    const requestedTermId = options.termId !== undefined ? options.termId : selectedTermId.value
    const data = await fetchOverview(client.value, {
      termId: requestedTermId || undefined,
      refresh: options.refresh,
    })

    session.value = data.session
    terms.value = data.terms ?? []
    if (options.termId !== undefined) {
      selectedTermId.value = options.termId
    } else if (!selectedTermId.value && data.selected_term_id) {
      selectedTermId.value = data.selected_term_id
    }
    const nextCourses = data.courses ?? []
    const sameTerm = options.termId === undefined || options.termId === prevTermId
    if (nextCourses.length > 0 || !data.course_error || !sameTerm || courses.value.length === 0) {
      courses.value = nextCourses
    }
    liveLessons.value = data.live_lessons ?? []
    recentTasks.value = data.recent_tasks ?? []
    runningTaskCount.value = data.running_task_count ?? 0
    completedTaskCount.value = data.completed_task_count ?? 0
    fileSummary.value = data.file_summary ?? { count: 0, size_bytes: 0 }
    courseError.value = data.course_error ?? null
    liveError.value = data.live_error ?? null
    overviewFromCache.value = Boolean(data.from_cache)
    cacheUpdatedAt.value = data.cache_updated_at ?? null

    // If logged in and terms list was stale/empty on refresh, sync terms explicitly
    if (options.refresh && data.session.is_logged_in && terms.value.length === 0) {
      try {
        const termsPayload = await fetchTerms(client.value, true)
        terms.value = termsPayload.terms ?? []
      } catch {
        // Non-blocking fallback
      }
    }
    return true
  } catch (error) {
    pushNotice({
      tone: 'danger',
      title: '同步课程概览失败',
      detail: extractErrorMessage(error),
    })
    return false
  } finally {
    overviewLoading.value = false
  }
}

async function loadDownloads(): Promise<void> {
  if (!client.value) return
  downloadsLoading.value = true
  downloadsError.value = null
  try {
    const data = await fetchDownloads(client.value)
    downloadedFiles.value = data.files ?? []
    downloadsAiSummaryEnabled.value = data.ai_summary_enabled ?? true
    fileSummary.value = {
      count: downloadedFiles.value.length,
      size_bytes: downloadedFiles.value.reduce((acc, f) => acc + (f.size_bytes || 0), 0),
    }
  } catch (error) {
    downloadsError.value = extractErrorMessage(error, '无法加载本地下载列表')
  } finally {
    downloadsLoading.value = false
  }
}

const detailLoader = createCourseDetailLoader(
  (id, refresh) => fetchCourseDetail(client.value!, id, refresh),
  detail => { courseDetail.value = detail },
  error => {
    if (!session.value?.is_logged_in && error instanceof PluginApiError && error.status === 409) {
      detailError.value = '该课程尚未缓存课次，请登录后查看'
      return
    }
    detailError.value = extractErrorMessage(error, '无法读取课程课次详情')
  },
  loading => { detailLoading.value = loading },
)

async function loadCourseDetail(courseId: string, refresh = false): Promise<void> {
  if (!client.value) return
  if (courseDetail.value?.course.id !== courseId) courseDetail.value = null
  detailError.value = null
  await detailLoader.load(courseId, refresh)
}

async function openCourse(courseId: string, lessonId: string | null = null): Promise<void> {
  selectedCourseId.value = courseId
  pendingLessonId.value = lessonId
  activeTab.value = 'detail'
  await Promise.all([
    loadCourseDetail(courseId, false),
    downloadedFiles.value.length === 0 ? loadDownloads() : Promise.resolve(),
  ])
}

async function enterLiveLesson(item: LiveLessonItem): Promise<void> {
  await openCourse(item.course_id, item.lesson_id)
}

async function handleTermChange(termId: string): Promise<void> {
  selectedTermId.value = termId
  await loadOverview({ termId, refresh: false })
}

async function refreshAfterLogin(): Promise<void> {
  const jobs: Promise<unknown>[] = [loadOverview({ refresh: true })]
  if (activeTab.value === 'detail' && selectedCourseId.value) {
    jobs.push(loadCourseDetail(selectedCourseId.value, true))
  }
  await Promise.all(jobs)
}

async function handleGlobalRefresh(): Promise<void> {
  if (!isConnected.value) return
  if (!session.value?.is_logged_in) {
    if (activeTab.value !== 'downloads') {
      pushNotice({ tone: 'info', title: '请先登录课程录播' })
    }
    await Promise.all([loadOverview({ refresh: false }), loadDownloads()])
    return
  }
  const jobs: Promise<unknown>[] = [
    loadOverview({ refresh: true }),
    loadDownloads(),
  ]
  if (activeTab.value === 'detail' && selectedCourseId.value) {
    jobs.push(loadCourseDetail(selectedCourseId.value, true))
  }
  await Promise.all(jobs)
}

async function handleDetailRefresh(): Promise<void> {
  if (!selectedCourseId.value) return
  if (!session.value?.is_logged_in) {
    pushNotice({ tone: 'info', title: '请先登录课程录播' })
    return
  }
  await loadCourseDetail(selectedCourseId.value, true)
}

async function handleTabChange(tab: WorkspaceTabId): Promise<void> {
  activeTab.value = tab
  if (tab === 'detail' && selectedCourseId.value && !detailLoading.value) {
    await loadCourseDetail(selectedCourseId.value)
  }
  if (tab === 'downloads' && isConnected.value) {
    await loadDownloads()
  }
}

async function handleAuthLogin(): Promise<void> {
  if (!client.value) return
  authBusy.value = 'login'
  try {
    const res = await triggerAuthLogin(client.value)
    session.value = session.value
      ? { ...session.value, is_logging_in: true }
      : { is_logged_in: false, is_logging_in: true, message: '登录中…', saved_at: null, cookie_count: 0 }
    handleTaskStarted(res.task)
    pushNotice({
      tone: 'info',
      title: '已启动登录任务',
    })
  } catch (error) {
    pushNotice({
      tone: 'danger',
      title: '触发登录失败',
      detail: extractErrorMessage(error),
    })
  } finally {
    authBusy.value = null
  }
}

async function handleAuthVerify(): Promise<void> {
  if (!client.value) return
  authBusy.value = 'verify'
  try {
    const res = await triggerAuthVerify(client.value)
    session.value = session.value
      ? { ...session.value, is_logging_in: true }
      : { is_logged_in: false, is_logging_in: true, message: '正在检查登录状态', saved_at: null, cookie_count: 0 }
    handleTaskStarted(res.task)
    pushNotice({
      tone: 'info',
      title: '正在检查登录状态',
    })
  } catch (error) {
    pushNotice({
      tone: 'danger',
      title: '触发会话验证失败',
      detail: extractErrorMessage(error),
    })
  } finally {
    authBusy.value = null
  }
}

async function handleAuthLogout(): Promise<void> {
  if (!client.value) return
  authBusy.value = 'logout'
  try {
    const res = await triggerAuthLogout(client.value)
    detailLoader.cancel()
    detailError.value = null
    liveLessons.value = []
    session.value = res.session
    const jobs: Promise<unknown>[] = [loadOverview({ refresh: false })]
    if (activeTab.value === 'detail' && selectedCourseId.value) {
      jobs.push(loadCourseDetail(selectedCourseId.value, false))
    }
    await Promise.all(jobs)
    pushNotice({
      tone: 'success',
      title: '已退出登录',
    })
  } catch (error) {
    pushNotice({
      tone: 'danger',
      title: '退出会话失败',
      detail: extractErrorMessage(error),
    })
  } finally {
    authBusy.value = null
  }
}

function handleTaskStarted(task: TaskSummary): void {
  recentTasks.value = [task, ...recentTasks.value.filter((t) => t.id !== task.id)].slice(0, 5)
  if (task.status === 'running' || task.status === 'queued') {
    runningTaskCount.value += 1
  }
}

async function bootstrap(): Promise<void> {
  await connect()
  if (isConnected.value) {
    const params = new URLSearchParams(window.location.search)
    if (params.get('tab') === 'downloads') activeTab.value = 'downloads'
    await Promise.all([loadOverview(), loadDownloads()])
    const course = params.get('course_id')
    if (course) await openCourse(course, params.get('lesson_id'))
  }
}

// Reconcile tasks started here or startup login recovery with the host.
let taskTimer: number | undefined
watch(
  () => runningTaskCount.value > 0 || Boolean(session.value?.is_logging_in),
  (active) => {
    window.clearInterval(taskTimer)
    taskTimer = undefined
    if (!active) return
    let polling = false
    let failed = false
    taskTimer = window.setInterval(async () => {
      if (polling || overviewLoading.value || !isConnected.value || !client.value) return
      polling = true
      try {
        const status = await fetchTaskStatus(client.value)
        failed = false
        const wasLoggedIn = Boolean(session.value?.is_logged_in)
        const loginFinished = session.value?.is_logging_in && !status.session.is_logging_in
        session.value = status.session
        recentTasks.value = status.recent_tasks
        runningTaskCount.value = status.running_task_count
        completedTaskCount.value = status.completed_task_count
        if ((loginFinished || !wasLoggedIn) && status.session.is_logged_in) {
          await refreshAfterLogin()
        } else if (loginFinished) {
          await loadOverview({ refresh: false })
        }
        if (!runningTaskCount.value && !session.value?.is_logging_in) await loadDownloads()
      } catch (error) {
        if (failed) return
        failed = true
        pushNotice({ tone: 'danger', title: '读取任务状态失败', detail: extractErrorMessage(error) })
      } finally {
        polling = false
      }
    }, 2000)
  },
)
let checkingSessionOnFocus = false
async function checkSessionOnWindowReturn(): Promise<void> {
  if (
    checkingSessionOnFocus
    || overviewLoading.value
    || !isConnected.value
    || !client.value
    || session.value?.is_logged_in
  ) {
    return
  }
  checkingSessionOnFocus = true
  try {
    const status = await fetchTaskStatus(client.value)
    const loginFinished = Boolean(session.value?.is_logging_in) && !status.session.is_logging_in
    session.value = status.session
    recentTasks.value = status.recent_tasks
    runningTaskCount.value = status.running_task_count
    completedTaskCount.value = status.completed_task_count
    if (status.session.is_logged_in) {
      await refreshAfterLogin()
    } else if (loginFinished) {
      await loadOverview({ refresh: false })
    }
  } catch {
    // Silent background check
  } finally {
    checkingSessionOnFocus = false
  }
}

function handleWindowFocus(): void {
  void checkSessionOnWindowReturn()
}

function handleVisibilityChange(): void {
  if (document.visibilityState === 'visible') {
    void checkSessionOnWindowReturn()
  }
}

onUnmounted(() => {
  window.clearInterval(taskTimer)
  window.removeEventListener('focus', handleWindowFocus)
  document.removeEventListener('visibilitychange', handleVisibilityChange)
  for (const timer of noticeTimers.values()) {
    window.clearTimeout(timer)
  }
  noticeTimers.clear()
})

onMounted(() => {
  window.addEventListener('focus', handleWindowFocus)
  document.addEventListener('visibilitychange', handleVisibilityChange)
  void bootstrap()
})
</script>

<template>
  <div class="cr-app" data-fc-tag="dot">
    <ClassroomHeader
      :active-tab="activeTab"
      :session="session"
      :terms="terms"
      :selected-term-id="selectedTermId"
      :course-count="courses.length"
      :live-count="liveLessons.length"
      :download-count="downloadedFiles.length || fileSummary.count"
      :selected-course-title="courseDetail?.course.title ?? null"
      :from-cache="overviewFromCache"
      :connected="isConnected"
      :refreshing="isRefreshing"
      :auth-busy="authBusy"
      @update:active-tab="handleTabChange"
      @update:selected-term-id="handleTermChange"
      @refresh="handleGlobalRefresh"
      @auth-login="handleAuthLogin"
      @auth-verify="handleAuthVerify"
      @auth-logout="handleAuthLogout"
    />

    <main class="cr-main">
      <!-- Connecting State -->
      <FcCard v-if="mode === 'connecting'" class="cr-connecting-card">
        <div class="cr-connecting-state">
          <span class="fc-spinner" />
          <div>
            <div class="cr-connecting-state__title">正在加载课程…</div>

          </div>
        </div>
      </FcCard>

      <!-- Standalone / Offline Preview Notice -->
      <template v-else-if="mode === 'standalone'">
        <FcBanner tone="info" title="预览模式">
          请在桌面应用中打开课程。
          <template #action>
            <FcButton variant="secondary" size="sm" @click="toggleStandaloneTheme">
              切换为{{ theme === 'dark' ? '浅色' : '深色' }}主题
            </FcButton>
          </template>
        </FcBanner>

      </template>

      <!-- Bridge Error Notice -->
      <FcBanner v-else-if="mode === 'error'" tone="danger" title="连接失败">
        {{ statusDetail }}
        <template #action>
          <FcButton variant="primary" size="sm" @click="bootstrap">重新连接</FcButton>
        </template>
      </FcBanner>

      <!-- Connected Workspace -->
      <template v-else>
        <!-- Global Action Notices -->
        <div v-if="notices.length > 0" class="cr-notice-stack" aria-live="polite">
          <FcBanner
            v-for="notice in notices"
            :key="notice.id"
            :tone="notice.tone"
            :title="notice.title"
            dismissible
            @dismiss="dismissNotice(notice.id)"
          >
            <template v-if="notice.detail">{{ notice.detail }}</template>
          </FcBanner>
        </div>

        <CoursesView
          v-if="activeTab === 'courses'"
          :session="session"
          :courses="courses"
          :live-lessons="liveLessons"
          :recent-tasks="recentTasks"
          :running-task-count="runningTaskCount"
          :completed-task-count="completedTaskCount"
          :file-summary="fileSummary"
          :selected-term="selectedTerm"
          :course-error="courseError"
          :live-error="liveError"
          :from-cache="overviewFromCache"
          :loading="overviewLoading"
          :connected="isConnected"
          :auth-busy="authBusy"
          @open-course="openCourse"
          @enter-live="enterLiveLesson"
          @open-downloads="handleTabChange('downloads')"
          @auth-login="handleAuthLogin"
          @refresh="handleGlobalRefresh"
        />

        <CourseDetailView
          v-else-if="activeTab === 'detail'"
          :client="client"
          :session="session"
          :detail="courseDetail"
          :initial-lesson-id="pendingLessonId"
          :downloaded-files="downloadedFiles"
          :loading="detailLoading"
          :error="detailError"
          @back="activeTab = 'courses'"
          @refresh="handleDetailRefresh"
          @open-downloads="handleTabChange('downloads')"
          @auth-login="handleAuthLogin"
          @task-started="handleTaskStarted"
          @notify="pushNotice"
        />

        <DownloadsView
          v-else
          :client="client"
          :files="downloadedFiles"
          :ai-summary-enabled="downloadsAiSummaryEnabled"
          :loading="downloadsLoading"
          :error="downloadsError"
          @refresh="loadDownloads"
          @notify="pushNotice"
        />
      </template>
    </main>
  </div>
</template>
