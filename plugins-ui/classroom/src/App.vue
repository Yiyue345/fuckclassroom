<script setup lang="ts">
import { FcBanner, FcButton, FcCard, FcEmptyState } from '@fuckclassroom/ui-kit'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import ClassroomHeader from './components/ClassroomHeader.vue'
import CourseDetailView from './components/CourseDetailView.vue'
import CoursesView from './components/CoursesView.vue'
import DownloadsView from './components/DownloadsView.vue'
import { usePluginClient } from './composables/usePluginClient'
import {
  extractErrorMessage,
  fetchCourseDetail,
  fetchDownloads,
  fetchOverview,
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
  const id = ++noticeCounter
  notices.value = [{ id, ...payload }, ...notices.value].slice(0, 3)
  window.setTimeout(() => {
    dismissNotice(id)
  }, 8000)
}

function dismissNotice(id: number): void {
  notices.value = notices.value.filter((item) => item.id !== id)
}

async function loadOverview(options: { refresh?: boolean; termId?: string } = {}): Promise<void> {
  if (!client.value) return
  overviewLoading.value = true
  try {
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
    courses.value = data.courses ?? []
    liveLessons.value = data.live_lessons ?? []
    recentTasks.value = data.recent_tasks ?? []
    runningTaskCount.value = data.running_task_count ?? 0
    completedTaskCount.value = data.completed_task_count ?? 0
    fileSummary.value = data.file_summary ?? { count: 0, size_bytes: 0 }
    courseError.value = data.course_error ?? null
    liveError.value = data.live_error ?? null

    // If logged in and terms list was stale/empty on refresh, sync terms explicitly
    if (options.refresh && data.session.is_logged_in && terms.value.length === 0) {
      try {
        const termsPayload = await fetchTerms(client.value, true)
        terms.value = termsPayload.terms ?? []
      } catch {
        // Non-blocking fallback
      }
    }
  } catch (error) {
    pushNotice({
      tone: 'danger',
      title: '同步课程概览失败',
      detail: extractErrorMessage(error),
    })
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

async function loadCourseDetail(courseId: string, refresh = false): Promise<void> {
  if (!client.value) return
  detailLoading.value = true
  detailError.value = null
  try {
    courseDetail.value = await fetchCourseDetail(client.value, courseId, refresh)
  } catch (error) {
    detailError.value = extractErrorMessage(error, '无法读取课程课次详情')
  } finally {
    detailLoading.value = false
  }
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

async function handleGlobalRefresh(): Promise<void> {
  if (!isConnected.value) return
  const jobs: Promise<unknown>[] = [
    loadOverview({ refresh: true }),
    loadDownloads(),
  ]
  if (activeTab.value === 'detail' && selectedCourseId.value) {
    jobs.push(loadCourseDetail(selectedCourseId.value, true))
  }
  await Promise.all(jobs)
}

async function handleTabChange(tab: WorkspaceTabId): Promise<void> {
  activeTab.value = tab
  if (tab === 'downloads' && isConnected.value) {
    await loadDownloads()
  }
}

async function handleAuthLogin(): Promise<void> {
  if (!client.value) return
  authBusy.value = 'login'
  try {
    const res = await triggerAuthLogin(client.value)
    handleTaskStarted(res.task)
    pushNotice({
      tone: 'info',
      title: '已启动课程录播登录任务',
      detail: '请在弹出的验证窗口或任务中心完成登录，完成后自动同步课程。',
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
    handleTaskStarted(res.task)
    pushNotice({
      tone: 'info',
      title: '已提交会话验证任务',
      detail: `任务编号 ${res.task.id}，系统正在校验当前登录态或尝试自动续期。`,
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
    session.value = res.session
    courses.value = []
    liveLessons.value = []
    courseDetail.value = null
    selectedCourseId.value = null
    pushNotice({
      tone: 'success',
      title: '已退出课程录播会话',
      detail: '本地已下载的文件仍保留在「文件管理」中，可继续离线播放。',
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

// Reconcile tasks started here with the host after login, verification or download.
let taskTimer: number | undefined
watch(() => runningTaskCount.value > 0, (running) => {
  window.clearInterval(taskTimer)
  if (!running) return
  taskTimer = window.setInterval(async () => {
    if (overviewLoading.value || !isConnected.value) return
    await loadOverview()
    if (!runningTaskCount.value) await loadDownloads()
  }, 3000)
})
onUnmounted(() => window.clearInterval(taskTimer))

onMounted(() => {
  void bootstrap()
})
</script>

<template>
  <div class="cr-app">
    <ClassroomHeader
      :active-tab="activeTab"
      :session="session"
      :terms="terms"
      :selected-term-id="selectedTermId"
      :course-count="courses.length"
      :live-count="liveLessons.length"
      :download-count="downloadedFiles.length || fileSummary.count"
      :selected-course-title="courseDetail?.course.title ?? null"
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
            <div class="cr-connecting-state__title">正在初始化课程录播工作台…</div>
            <div class="cr-connecting-state__sub">正在与桌面宿主建立作用域隔离授权并同步主题</div>
          </div>
        </div>
      </FcCard>

      <!-- Standalone / Offline Preview Notice -->
      <template v-else-if="mode === 'standalone'">
        <FcBanner tone="info" title="独立预览 / 离线演示模式">
          {{ statusDetail }}
          <template #action>
            <FcButton variant="secondary" size="sm" @click="toggleStandaloneTheme">
              切换为{{ theme === 'dark' ? '浅色' : '深色' }}主题
            </FcButton>
          </template>
        </FcBanner>

        <FcCard
          title="课程录播独立业务插件（Vue 3 + Plugin UI SDK v1）"
          subtitle="零外部 CDN · 作用域隔离认证 · 实时主题同步"
        >
          <FcEmptyState
            title="请在 FuckClassroom 桌面端打开此页面"
            description="本插件通过 Tauri 子 WebView 提供的 #child= 一次性凭证完成握手，获取仅限于 classroom 命名空间的 Bearer 令牌、HLS 直播流代理、同步课件拉取与本地 HMAC 媒体签名。"
          >
            <template #action>
              <FcButton variant="primary" size="sm" @click="bootstrap">
                重新检测宿主连接
              </FcButton>
            </template>
          </FcEmptyState>
        </FcCard>
      </template>

      <!-- Bridge Error Notice -->
      <FcBanner v-else-if="mode === 'error'" tone="danger" title="无法连接桌面桥接服务">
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
          :loading="overviewLoading"
          :connected="isConnected"
          :auth-busy="authBusy"
          @open-course="openCourse"
          @enter-live="enterLiveLesson"
          @open-downloads="handleTabChange('downloads')"
          @auth-login="handleAuthLogin"
          @refresh="loadOverview({ refresh: true })"
        />

        <CourseDetailView
          v-else-if="activeTab === 'detail'"
          :client="client"
          :detail="courseDetail"
          :initial-lesson-id="pendingLessonId"
          :downloaded-files="downloadedFiles"
          :loading="detailLoading"
          :error="detailError"
          @back="activeTab = 'courses'"
          @refresh="selectedCourseId && loadCourseDetail(selectedCourseId, true)"
          @open-downloads="handleTabChange('downloads')"
          @task-started="handleTaskStarted"
          @notify="pushNotice"
        />

        <DownloadsView
          v-else
          :client="client"
          :files="downloadedFiles"
          :loading="downloadsLoading"
          :error="downloadsError"
          @refresh="loadDownloads"
          @notify="pushNotice"
        />
      </template>
    </main>
  </div>
</template>
